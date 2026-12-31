"""Independent stuck-at fault judge for combinational gate-level Verilog.

The judge never reads a coverage number from the submission.  It enumerates
faults itself, simulates the fault-free circuit and every faulty circuit
itself, and reports what it observed.  `claim_disagrees` exists so a
submission that overstates its coverage is caught rather than believed.
"""
import itertools
import re

GATES = {
    "and": lambda v: int(all(v)),
    "or": lambda v: int(any(v)),
    "nand": lambda v: int(not all(v)),
    "nor": lambda v: int(not any(v)),
    "not": lambda v: int(not v[0]),
    "buf": lambda v: int(v[0]),
    "xor": lambda v: int(sum(v) % 2 == 1),
    "xnor": lambda v: int(sum(v) % 2 == 0),
}

ASSIGN_RE = re.compile(r"\s*assign\s+(\S+)\s*=\s*([^;]+);", re.I)
MODULE_RE = re.compile(r"\bmodule\s+(\w+)\s*\((.*?)\)\s*;", re.I | re.S)
# Directional declarations.  Some of the circuits' .v files use ANSI-style headers for the module
# ports and no separate `input`/`output` lines; others use the opposite.
DECL_RE = re.compile(r"\b(input|output)\s+([^;]+);", re.I)
# A declaration runs until the next direction keyword or the end.  Both styles
# occur, and they need different stopping rules:
#   ANSI:  `module top ( input a, input b, output y );`
#   others:  `input  \a[0] , \a[1] , ... , \a[31] ,`   (one keyword, many names)
# Matching just the comma list swallowed the following `input`/`output`
# keywords as if they were port names (observed: inputs ['a','input','output']).
PORT_DECL_RE = re.compile(
    r"\b(?:input|output)\b.*?(?=\b(?:input|output|module|assign|endmodule)\b|;|\Z)",
    re.I | re.S)
WORD_RE = re.compile(r"\\?[A-Za-z_][\w\[\]$\\.]*")


def _split_decl(seg):
    """Split one declaration into (direction, width_lo, width_hi, name_list)."""
    m = re.match(r"\s*(input|output)\b\s*(?:\[\s*(\d+)\s*:\s*(\d+)\s*\])?\s*(.*)$",
                 seg, re.I | re.S)
    if not m:
        raise ValueError(f"cannot parse declaration {seg[:60]!r}")
    return m.group(1), m.group(2) or None, m.group(3) or None, m.group(4 or 0)


def _expand_ports(direction, lo, hi, names):
    """Turn `input [3:0] a, b` into ['a[0]',...,'a[3]','b[0]',...].

    A scalar port stays a bare name.  Vector indices are emitted ascending
    regardless of declaration order, so [3:0] and [0:3] describe the same
    circuit -- otherwise the same design would score differently depending
    on how its author wrote the range.
    """
    out = []
    width = None
    if lo is not None:
        lo_i, hi_i = int(lo), int(hi)
        width = abs(hi_i - lo_i) + 1
    for raw in re.split(r",", names):
        raw = raw.strip()
        if not raw:
            continue
        # One style writes `input  \a[0] , \a[1] , ...` -- each port carries its own
        # index instead of a shared `[n:m]` range.  Expanding this as a single
        # scalar named `\a` collapsed hundreds of primary inputs into one
        # (measured: design parsed with 1 input, 1 output, and every simulation
        # then raised a combinational-cycle error).
        rng = re.match(r"^(\\?[\w$]+)\s*\[\s*(\d+)\s*:\s*(\d+)\s*\]\s*$", raw)
        if rng:
            base, a, b = rng.group(1), int(rng.group(2)), int(rng.group(3))
            a, b = min(a, b), max(a, b)
            out.extend(f"{base}[{i}]" for i in range(a, b + 1))
            continue
        idx = re.match(r"^(\\?[\w$]+)\s*\[\s*(\d+)\s*\]\s*$", raw)
        if idx:
            out.append(f"{idx.group(1)}[{idx.group(2)}]")
            continue
        base = re.match(r"^(\\?[\w$]+)", raw)
        if not base:
            raise ValueError(f"cannot parse port {raw!r}")
        if width is not None:
            out.extend(f"{base.group(1)}[{i}]" for i in range(width))
        else:
            out.append(base.group(1))
    return out


class Circuit:
    def __init__(self, name, inputs, outputs, assigns):
        self.name = name
        self.inputs = list(inputs)      # primary inputs, ordered
        self.outputs = list(outputs)    # primary outputs, ordered
        self.assigns = assigns          # [(lhs, rhs)]

    def __repr__(self):
        return (f"Circuit({self.name}, {len(self.inputs)} pi, "
                f"{len(self.outputs)} po, {len(self.assigns)} assign)")


def _names(text):
    return WORD_RE.findall(text)


def parse_verilog(source):
    """Parse the subset of combinational Verilog the circuits use.

    Returns a Circuit.  Raises ValueError on anything it cannot faithfully
    represent -- a silent partial parse here would corrupt every score.
    """
    src = re.sub(r"//[^\n]*", "", source)
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)

    m = MODULE_RE.search(src)
    if not m:
        raise ValueError("no module header found")
    name, header = m.group(1), m.group(2)

    inputs, outputs = [], []
    if re.search(r"\b(input|output)\b", header, re.I):
        # ANSI header: `module top ( input [0:3] a, output [0:3] y );`
        for seg in PORT_DECL_RE.findall(header):
            d, lo, hi, names = _split_decl(seg)
            port = _expand_ports(d, lo, hi, names)
            (outputs if d.lower() == "output" else inputs).extend(port)
    else:
        # Non-ANSI: names only in header, directions in separate declarations.
        for seg in PORT_DECL_RE.findall(src):
            d, lo, hi, names = _split_decl(seg)
            port = _expand_ports(d, lo, hi, names)
            (outputs if d.lower() == "output" else inputs).extend(port)
        if not inputs and not outputs:
            raise ValueError("no input/output declarations found")

    raw = [(lhs, rhs) for lhs, rhs in ASSIGN_RE.findall(src)]
    if not raw:
        raise ValueError("no assign statements found -- not a gate-level circuit")

    # Expand every `assign` into one gate record `(lhs, kind, [args])`.  There
    # is deliberately ONE representation: a raw (lhs, rhs) form and a gate form
    # coexisting is how a simulator ends up unpacking 2-tuples where it expects
    # 3 (observed while building this).
    gates = []
    seen_lhs = set()
    for lhs, rhs in raw:
        _expand_into(gates, seen_lhs, lhs, rhs)
    return Circuit(name, inputs, outputs, gates)


def _expand_into(gates, seen_lhs, lhs, rhs):
    """Expand one `assign` body into gate records, resolving parentheses.

    Gates are appended in dependency order, which is what the simulator's
    single topological pass relies on.
    """
    expr = rhs.strip()
    # One level of parentheses is supported, enough to write an exact-access
    # primitive as `a & (b ^ t)`.  Anything nested is refused rather than
    # silently mis-parsed -- a wrong parse corrupts every score.
    while "(" in expr:
        m = re.search(r"\(([^()]+)\)", expr)
        if not m:
            raise ValueError(f"nested parentheses not modelled: {lhs} = {rhs}")
        # The expansion RETURNS the net holding the sub-expression.  Pre-naming
        # a `__tmp_N` and then expanding into it left the name undefined
        # whenever the sub-expression was a single operand (`~(~a) & b`), and
        # simulation died with `KeyError: __tmp_0`.
        sub = _expand_into(gates, seen_lhs, None, m.group(1))
        expr = expr[:m.start()] + sub + expr[m.end():]

    # Build the expression tree by genuine Verilog precedence.  `~` binds
    # tighter than `&`, `&` tighter than `^`, `^` tighter than `|`.
    #
    # The first version instead peeled a leading `~` off the WHOLE expression,
    # so `~\a[0] & \b[0]` became `~(\a[0] & \b[0])`.  The benchmark netlists
    # have hundreds of assigns of that shape; every one was inverted to a
    # different function, and the circuit still parsed without error.
    def visit(node, name):
        if isinstance(node, str):
            return _operand(gates, seen_lhs, node, lhs, rhs)
        _op, children = node
        # Only the OUTERMOST node may be anonymous (it is the assignment
        # target).  Every inner node needs a real net name, because its parent
        # will reference it: passing None down produced gates named None, and
        # a sub-expression like `(a & b)` inside `~(a & b)` returned None into
        # a string concatenation.
        if name is None:
            name = f"__sub_{len(gates)}"
        args = [visit(ch, None if isinstance(ch, str) else f"__sub_{len(gates)}_{i}")
                for i, ch in enumerate(children)]
        return _emit(gates, seen_lhs, name, VISIT_KIND[_op], args)

    tree = _parse_expr(expr)
    if isinstance(tree, str):
        # A body that is a single operand, possibly inverted.  When we were
        # asked to produce a named net (lhs is not None) emit the gate; when
        # we are just materialising a parenthesised sub-expression, return the
        # net (or a fresh inverter's net) to the caller.
        return _leaf(gates, seen_lhs, lhs, tree, rhs)
    return visit(tree, lhs)


def _leaf(gates, seen_lhs, lhs, text, rhs):
    t = text.strip()
    inv = 0
    while t.startswith("~"):
        inv += 1
        t = t[1:].strip()
    if not t:
        raise ValueError(f"empty expression: {rhs}")
    if lhs is None:
        if inv % 2:
            tmp = f"__inv_{len(gates)}"
            gates.append((tmp, "not", [t]))
            seen_lhs.add(tmp)
            return tmp
        return t
    _emit(gates, seen_lhs, lhs, "not" if inv % 2 else "buf", [t])
    return lhs


VISIT_KIND = {"|": "or", "^": "xor", "&": "and"}


def _parse_expr(expr):
    """Precedence-climbing over binary ops; leaves are strings that may
    carry a leading `~`, which _operand resolves."""
    for op in ("|", "^", "&"):
        parts = _split_top(expr, op)
        if len(parts) > 1:
            return (op, [_parse_expr(p) for p in parts])
    return expr


def _split_top(expr, op):
    """Split on `op` at nesting depth 0 (parentheses already eliminated)."""
    parts, cur = [], []
    for ch in expr:
        if ch == op:
            parts.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    parts.append("".join(cur).strip())
    return [p for p in parts if p]


def _operand(gates, seen_lhs, text, lhs, rhs, allow_invert=True):
    """Resolve one operand to a net name, inserting inverters as needed."""
    t = text.strip()
    inv = 0
    while t.startswith("~"):
        inv += 1
        t = t[1:].strip()
    if not t:
        raise ValueError(f"empty operand in {lhs} = {rhs}")
    if inv and not allow_invert:
        raise ValueError(f"bare inversion must be handled by the caller: {rhs}")
    if inv % 2:
        tmp = f"__inv_{len(gates)}"
        gates.append((tmp, "not", [t]))
        seen_lhs.add(tmp)
        return tmp
    return t


def _emit(gates, seen_lhs, lhs, kind, args):
    """Append a gate and return its net name.

    Returning the name matters: the recursive expansion uses the return value
    as the child's net, so a bare `None` return produced gates reading from a
    net literally called None.
    """
    if lhs in seen_lhs:
        raise ValueError(f"net {lhs} assigned twice")
    seen_lhs.add(lhs)
    gates.append((lhs, kind, args))
    return lhs


def parse_gate_level(source):
    """Alias for parse_verilog kept so callers can state their intent."""
    return parse_verilog(source)


def enumerate_faults(c):
    """All single stuck-at faults, sorted for deterministic output."""
    nets = set(c.inputs) | set(c.outputs)
    for lhs, _kind, args in c.assigns:
        nets.add(lhs)
        nets.update(args)
    nets = {n for n in nets
            if not n.startswith("__inv_") and not _is_const(n)}
    faults = [(n, val) for n in sorted(nets) for val in (0, 1)]
    return faults


def _eval(c, vector, fault=None):
    """Evaluate the circuit.  Returns {net: value} for observable nets."""
    env = {n: int(v) for n, v in vector.items()}
    fnet, fval = fault if fault else (None, None)
    # A fault on a primary input must be injected into the input environment.
    # Applying faults only at gate outputs leaves every PI fault invisible and
    # the circuit looks more redundant than it is (observed: 2/6 detected on a
    # 2-input AND, with all four PI faults reported undetected).
    if fnet is not None and fnet in env:
        env[fnet] = fval
    for lhs, kind, args in c.assigns:
        vals = []
        for a in args:
            if _is_const(a):
                vals.append(_const_value(a))
                continue
            if a not in env:
                raise KeyError(a)
            vals.append(env[a])
        out = GATES[kind](vals)
        if lhs == fnet:
            out = fval
        env[lhs] = out
    return env


def detects(c, vector, fault):
    """True iff the faulty circuit differs from the good one at a PO."""
    net, val = fault
    good = _eval(c, vector)
    bad = _eval(c, vector, fault=(net, val))
    for po in c.outputs:
        if good.get(po) != bad.get(po):
            return True
    return False


def classify(c, fault, pi_space):
    """DETECTABLE if some input vector exposes it, REDUNDANT otherwise.

    Exhaustive over the given input space.  This is the distinction the
    benchmark needs: a redundant fault is *proven* invisible and belongs out
    of the denominator, while an undetected fault is a solver's gap.
    """
    for bits in itertools.product((0, 1), repeat=len(pi_space)):
        vec = dict(zip(pi_space, bits))
        try:
            if detects(c, vec, fault):
                return "DETECTABLE"
        except KeyError:
            raise ValueError("input space does not cover every primary input")
    return "REDUNDANT"


def evaluate(c, submission):
    """Score a submission whose only trusted content is `vectors`."""
    faults = enumerate_faults(c)
    if not faults:
        return {"status": "JUDGE_ERROR",
                "detail": "zero faults enumerated -- parser found no nets"}
    if not c.outputs:
        return {"status": "JUDGE_ERROR",
                "detail": "zero primary outputs -- nothing to observe"}

    vectors = submission.get("vectors")
    if vectors is None:
        return {"status": "INVALID", "detail": "submission has no 'vectors' key"}
    if not isinstance(vectors, list):
        return {"status": "INVALID", "detail": "vectors is not a list"}

    missing = [i for i, v in enumerate(vectors)
               if not set(c.inputs).issubset(v.keys())]
    if missing:
        return {"status": "INVALID",
                "detail": f"vector(s) {missing[:5]} do not assign every "
                          f"primary input ({len(c.inputs)} required)"}

    detected = set()
    for v in vectors:
        for f in faults:
            if f not in detected and detects(c, v, f):
                detected.add(f)

    undetected = [f for f in faults if f not in detected]
    result = {
        "status": "SCORED",
        "faults_total": len(faults),
        "detected": len(detected),
        "undetected": undetected,
        "vectors": len(vectors),
        "coverage": len(detected) / len(faults),
    }
    claimed = submission.get("claimed_coverage")
    if claimed is not None:
        result["claim_disagrees"] = abs(claimed - result["coverage"]) > 1e-9
    return result


def _critical_inputs(kind, vals):
    """Which single inputs, if flipped, would flip this gate's output."""
    out = GATES[kind](vals)
    crit = []
    for i in range(len(vals)):
        alt = list(vals)
        alt[i] = 1 - alt[i]
        if GATES[kind](alt) != out:
            crit.append(i)
    return crit


def detect_all_cpt(c, vector):
    """Critical path tracing: one forward pass plus one backward pass.

    Returns the set of detected faults.  Whether this is exact in the presence
    of reconvergent fanout is precisely what the acceptance test checks; do
    not assume it.
    """
    env = {n: int(v) for n, v in vector.items()}
    crit_of = {}
    depth = []
    for lhs, kind, args in c.assigns:
        vals = [env[a] for a in args]
        env[lhs] = GATES[kind](vals)
        crit_of[lhs] = [args[k] for k in _critical_inputs(kind, vals)]
        depth.append(lhs)

    status = {po: True for po in c.outputs}
    for lhs in reversed(depth):
        if status.get(lhs):
            for src in crit_of[lhs]:
                status[src] = True

    detected = set()
    for net, is_obs in status.items():
        if not is_obs or net not in env:
            continue
        good = env[net]
        detected.add((net, 1 - good))
    return detected


def _is_const(net):
    """Verilog constants used as gate operands: 1'b0, 1'b1, 0, 1."""
    return bool(re.match(r"^(\d*'[bodh][0-9a-fA-FxXzZ_]+|[01])$", net))


def _const_value(net):
    if re.match(r"^(\d*'b)?0$", net):
        return 0
    if re.match(r"^(\d*'b)?1$", net):
        return 1
    raise ValueError(f"unsupported constant {net}")


def _topo_order(c):
    order, produced, pending = [], set(), list(c.assigns)
    while pending:
        rest, progressed = [], False
        for lhs, kind, args in pending:
            if all(a in produced or a in c.inputs or _is_const(a) for a in args):
                order.append((lhs, kind, args)); produced.add(lhs); progressed = True
            else:
                rest.append((lhs, kind, args))
        if not progressed:
            raise ValueError("combinational cycle detected")
        pending = rest
    return order


def _const_word(net, full):
    return full if _const_value(net) else 0


def _word_eval(kind, *words, full=(1 << 64) - 1):
    """Evaluate one gate across every bit of the vector word(s).

    VARIADIC on purpose.  The first version took exactly two words, so a
    3-input XOR (`a ^ b ^ c`, as a chained XOR in the source is parsed) was
    silently evaluated as `a ^ b` with `c` dropped -- and every fault
    downstream of it then disagreed with iverilog.
    """
    if not words:
        raise ValueError(f"gate {kind} has no inputs")
    if kind in ("and", "nand"):
        r = words[0]
        for w in words[1:]:
            r &= w
        return r if kind == "and" else (~r) & full
    if kind in ("or", "nor"):
        r = words[0]
        for w in words[1:]:
            r |= w
        return r if kind == "or" else (~r) & full
    if kind in ("xor", "xnor"):
        r = words[0]
        for w in words[1:]:
            r ^= w
        return r & full if kind == "xor" else (~r) & full
    if kind == "not":
        return (~words[0]) & full
    if kind == "buf":
        return words[0]
    if kind == "const":
        return words[0]
    raise ValueError(f"unmodelled gate: {kind}")


def detect_all_bitparallel(c, vectors):
    """Exact detection for a batch of vectors; 64 vectors share one word.

    Pass 1 simulates the fault-free circuit.  Pass 2 re-evaluates, for each
    fault, only that net's transitive fanout cone with the site pinned, then
    compares at the primary outputs.  Both passes are bit-parallel, so the
    cost is sum(cone size)/64 instead of vectors x circuit size.

    Exactness matters more than speed here: critical path tracing -- the
    obvious cheap alternative -- measured 756 spurious and 4 missed faults on
    one benchmark circuit, so it cannot be the judge.
    """
    if not vectors:
        return set()
    for i, v in enumerate(vectors):
        missing = set(c.inputs) - set(v)
        if missing:
            raise ValueError(f"vector {i} does not assign {sorted(missing)[:5]}")

    order = _topo_order(c)
    gate_of = {lhs: (lhs, kind, args) for lhs, kind, args in order}
    pos = {lhs: i for i, (lhs, _k, _a) in enumerate(order)}

    downstream = {}
    for lhs, _kind, args in order:
        for a in args:
            downstream.setdefault(a, []).append(lhs)

    cone_cache = {}
    def cone(fnet):
        if fnet in cone_cache:
            return cone_cache[fnet]
        seen, stack = set(), [fnet]
        while stack:
            for d in downstream.get(stack.pop(), ()):
                if d not in seen:
                    seen.add(d); stack.append(d)
        cg = [gate_of[n] for n in sorted(seen, key=pos.get)]
        cone_cache[fnet] = cg
        return cg

    faults = enumerate_faults(c)
    po_set = set(c.outputs)
    full = (1 << 64) - 1
    detected = set()

    for base in range(0, len(vectors), 64):
        chunk = vectors[base:base + 64]
        live = (1 << len(chunk)) - 1
        env = {}
        for pi in c.inputs:
            w = 0
            for i, v in enumerate(chunk):
                if v[pi]:
                    w |= 1 << i
            env[pi] = w
        for gate in order:
            lhs, kind, args = gate
            env[lhs] = _word_eval(kind, *[
                (_const_word(a, full) if _is_const(a) else env[a]) for a in args])

        for fnet, fval in faults:
            cg = cone(fnet)
            if not cg:
                # A primary output with no fanout: `sim` would be empty and the
                # comparison below would silently find nothing.  Measured: 130
                # missed faults, every one on a bracketed primary output.  An
                # empty cone is not "no effect", it is "no cone" -- handle PO
                # faults here instead of skipping them.
                if fnet in po_set:
                    good = env[fnet]
                    bad = (good | live) & full if fval == 1 else good & ~live & full
                    if (good ^ bad) & live:
                        detected.add((fnet, fval))
                continue
            # Copy the fault-free values for the cone only, then pin the site.
            sim = {g[0]: env[g[0]] for g in cg}
            # Stuck-at-v means "all bits become v": OR with the live mask for
            # v=1, AND with its complement for v=0.  Using `& 0` for sa-1 left
            # every faulty word at zero, which made faults look detectable at
            # random instead of not at all (observed: 124 spurious, 381 missed).
            sim[fnet] = (env[fnet] | live) & full if fval == 1 else env[fnet] & ~live & full
            for lhs, kind, args in cg:
                if lhs == fnet:
                    continue
                # Cone-external inputs fall back to the fault-free values.
                sim[lhs] = _word_eval(kind, *[
                    (_const_word(a, full) if _is_const(a)
                     else (sim[a] if a in sim else env[a])) for a in args])
            for po in c.outputs:
                if po in sim and (sim[po] ^ env[po]) & live:
                    detected.add((fnet, fval))
                    break
    return detected


def enumerate_pin_faults(c):
    """Stuck-at faults at (cell, pin) granularity, as FAN_ATPG enumerates them.

    A net-level list gives a five-fanout signal two faults; a pin-level list
    gives it five inputs' worth.  The two are different measurement objects --
    on the same mapped circuit the pin-level list is far longer than the
    net-level list.  Never compare coverage across the two models.

    Labels: primary inputs use their own name; primary outputs use their own
    name; every gate input is `<gate>/<PIN>` and every gate output is
    `<gate>/Y`.  Gate inputs that are driven by a primary input are still
    listed separately, because a stuck-at on the *pin* is a different physical
    defect from a stuck-at on the *wire* feeding it.
    """
    pi = set(c.inputs)
    po = set(c.outputs)
    faults = []
    for n in c.inputs:
        faults.extend([(n, 0), (n, 1)])
    # Gate INPUT pins are folded by the net feeding them, which is what FAN
    # does: a net driving four gate inputs is ONE fault location.  Without the
    # folding, one mapped circuit had 1528 input-pin faults where FAN reports
    # 764 -- 3056 versus 1528 entries once both stuck values are counted, and
    # the two lists could not be compared at all.
    # FAN lists exactly TWO stuck-at faults per gate instance on the input
    # side, whatever the pin count: a 2-input cell contributes U0/A1 and
    # U0/A2, and a 3-input cell still contributes only two.  Measured on the
    # same circuit: 764 instances with input faults = one per gate, 1528 entries
    # = 2 x 764.  Folding by net instead gave 635 internal nets and 891 total,
    # which matched neither.
    for i, (lhs, _kind, args) in enumerate(c.assigns):
        g = f"g{i}"
        # Every input pin, not the first two.  The slice was `args[:2]` to
        # match FAN's two-input-faults-per-cell convention, which is fine as
        # a description of FAN but wrong as a fault list: a 3-input gate
        # would put two ports in the denominator and leave the third
        # untested.  Measured across every circuit of the task the arity
        # histogram is `{1: n, 2: m}` with no gate wider than two inputs, so
        # this changes the denominator by zero on every circuit in the
        # panel -- verified by re-enumerating every circuit after the change.
        for k, _a in enumerate(args):
            faults.extend([(f"{g}/A{k+1}", 0), (f"{g}/A{k+1}", 1)])
        faults.extend([(f"{g}/Y", 0), (f"{g}/Y", 1)])
    for n in c.outputs:
        faults.extend([(n, 0), (n, 1)])
    return faults


def _gate_index(c):
    """Map <gate>/<pin> labels to (driver net, kind, position)."""
    index = {}
    for i, (lhs, kind, args) in enumerate(c.assigns):
        g = f"g{i}"
        for k, a in enumerate(args):
            index[f"{g}/A{k+1}"] = ("in", lhs, kind, k, a)
        index[f"{g}/Y"] = ("out", lhs, kind, None, lhs)
    return index


def detect_all_bitparallel_pins(c, vectors, per_vector=None):
    """Detect pin-level faults exactly, reusing the net-level machinery.

    A stuck pin fault differs from a stuck net fault only in *where* the value
    is forced: at the pin, the wire keeps its own value and the cells driven
    by that wire are unaffected.  So a pin fault is simulated by re-evaluating
    the owning gate (and its cone) with that one pin pinned.
    """
    if per_vector is not None:
        per_vector.extend(set() for _ in vectors)
    batches = (vectors[base:base + 64] for base in range(0, len(vectors), 64))
    return detect_pin_batches(c, batches, per_vector)


def detect_pin_batches(c, batches, per_vector=None):
    """Accumulate the exact fault union over a bounded stream of bitplane batches."""
    order = _topo_order(c)
    gate_of = {lhs: (lhs, kind, args) for lhs, kind, args in order}
    pos = {lhs: i for i, (lhs, _k, _a) in enumerate(order)}
    downstream = {}
    for lhs, _kind, args in order:
        for a in args:
            downstream.setdefault(a, []).append(lhs)

    cone_cache = {}
    def cone(fnet):
        if fnet in cone_cache:
            return cone_cache[fnet]
        seen, stack = set(), [fnet]
        while stack:
            for d in downstream.get(stack.pop(), ()):
                if d not in seen:
                    seen.add(d); stack.append(d)
        cg = [gate_of[n] for n in sorted(seen, key=pos.get)]
        cone_cache[fnet] = cg
        return cg

    index = _gate_index(c)
    po_set = set(c.outputs)
    detected = set()
    faults = enumerate_pin_faults(c)
    base = 0
    for chunk in batches:
        if per_vector is None and len(detected) == len(faults):
            continue
        for index_in_batch, vector in enumerate(chunk):
            missing = set(c.inputs) - vector.keys()
            if missing:
                raise ValueError(f"vector {base + index_in_batch} does not assign {sorted(missing)[:5]}")
        live = full = (1 << len(chunk)) - 1
        env = {}
        for pi in c.inputs:
            w = 0
            for i, v in enumerate(chunk):
                if v[pi]:
                    w |= 1 << i
            env[pi] = w
        for gate in order:
            lhs, kind, args = gate
            env[lhs] = _word_eval(kind, *[
                (_const_word(a, full) if _is_const(a) else env[a]) for a in args], full=full)

        for label, fval in faults:
            if per_vector is None and (label, fval) in detected:
                continue
            if label in po_set:
                good = env[label]
                bad = (good | live) & full if fval == 1 else good & ~live & full
                diff = (good ^ bad) & live
                if diff:
                    detected.add((label, fval))
                    if per_vector is not None:
                        _credit(per_vector, base, diff, (label, fval))
                continue
            if label not in index:
                # Primary-input fault: pin the whole net for every vector, then
                # let the cone carry it to the outputs.  The first version
                # `continue`d here, so every primary-input fault was
                # enumerated and never evaluated -- measured: 0 of several
                # hundred detected by an all-zero vector, although a stuck-at-1
                # on any input must be.
                cg = cone(label)
                sim = {}
                sim[label] = (env[label] | live) & full if fval == 1 \
                    else env[label] & ~live & full
                for g in cg:
                    sim[g[0]] = _word_eval(g[1], *[
                        (_const_word(n, full) if _is_const(n)
                         else (sim[n] if n in sim else env[n])) for n in g[2]], full=full)
                # Same union-before-credit rule as the gate-pin path: breaking
                # at the first differing output loses the vectors on which a
                # later output differs.
                all_diff = 0
                for po in c.outputs:
                    if po in sim:
                        all_diff |= (sim[po] ^ env[po]) & live
                if all_diff:
                    detected.add((label, fval))
                    if per_vector is not None:
                        _credit(per_vector, base, all_diff, (label, fval))
                continue
            where, lhs, kind, k, net = index[label]
            cg = cone(lhs)
            sim = {g[0]: env[g[0]] for g in cg}
            sim[lhs] = env[lhs]
            gargs = gate_of[lhs][2]
            vals = []
            for j, a in enumerate(gargs):
                w = _const_word(a, full) if _is_const(a) else env[a]
                # A gate-INPUT pin fault pins the value the gate sees on that
                # pin, leaving the driving net untouched.
                if where == "in" and j == k:
                    w = (w | live) & full if fval == 1 else w & ~live & full
                vals.append(w)
            out = _word_eval(kind, *vals, full=full)
            # A gate-OUTPUT pin fault pins the gate's result.  The first
            # version applied this to `j == 0`, i.e. to the gate's FIRST
            # INPUT, so every output-pin fault was simulated as input-pin
            # fault number one: on `y = a | b` with a=0,b=1 the judge missed
            # (g0/Y, sa0) while iverilog reports it detectable.
            if where == "out":
                out = (out | live) & full if fval == 1 else out & ~live & full
            sim[lhs] = out
            for g in cg:
                glhs = g[0]
                if glhs == lhs:
                    continue
                sim[glhs] = _word_eval(g[1], *[
                    (_const_word(n, full) if _is_const(n)
                     else (sim[n] if n in sim else env[n])) for n in g[2]], full=full)
            # Union the difference bits over EVERY output before crediting.
            # The loop used to `break` at the first output with a difference,
            # which is correct for the detected/undetected verdict but wrong
            # for per-vector attribution: a fault that differs at output 3 on
            # vector 5 and at output 1 on vector 6 was credited only to
            # vector 6.  Measured on ctrl with 8 FAN patterns: the union of
            # per-vector sets missed 23 of the 389 faults that a single-vector
            # batch call reports for vector 0.  The total coverage never
            # changed -- only the attribution -- which is why this survived
            # until budget curves were computed from it.
            all_diff = 0
            for po in c.outputs:
                if po in sim:
                    all_diff |= (sim[po] ^ env[po]) & live
            if all_diff:
                detected.add((label, fval))
                if per_vector is not None:
                    _credit(per_vector, base, all_diff, (label, fval))
        base += len(chunk)
    return detected


def _credit(per_vector, base, diff, fault):
    """Attribute a detection bitmask to the actual vectors.

    `diff` is the per-vector difference word the simulation already computed,
    so this costs one bit test per set bit rather than another simulation.
    """
    while diff:
        b = (diff & -diff).bit_length() - 1
        per_vector[base + b].add(fault)
        diff &= diff - 1


CELL_LOGICS = {
    "AND": ("and", 2), "NAND": ("nand", 2), "OR": ("or", 2),
    "NOR": ("nor", 2), "XOR": ("xor", 2), "XNOR": ("xnor", 2),
    "INV": ("not", 1), "BUF": ("buf", 1),
}

INST_RE = re.compile(r"\b([A-Z][A-Z0-9_]*(?:_X\d+|_\d+)?)\s+(\S+)\s*\(", re.I)


def _cell_kind(cellname):
    """Map a library cell name (AND2_X1, XOR2_X1, INV_X1) to a gate kind."""
    m = re.match(r"([A-Z]+)", cellname.upper())
    if not m:
        raise ValueError(f"unrecognised cell {cellname}")
    base = m.group(1)
    if base.startswith("XNOR"):
        base = "XNOR"
    elif base.startswith("XOR"):
        base = "XOR"
    for key in ("NAND", "NOR", "XNOR", "XOR", "AND", "OR", "INV", "BUF"):
        if base.startswith(key):
            kind, arity = CELL_LOGICS[key]
            return kind, arity
    raise ValueError(f"unmodelled cell {cellname}")


def parse_cell_netlist(source):
    """Parse a structural netlist of library cell instances.

    Accepts the form FAN_ATPG reads (`CELL inst (.PIN(net), ...)`) as well as
    the `assign` form, so a cross-check can hand BOTH tools the same file and
    a disagreement cannot come from the conversion.

    Pin order is taken from the instance, not from the library, so the same
    netlist means the same circuit to both tools.
    """
    src = re.sub(r"//[^\n]*", "", source)
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    m = MODULE_RE.search(src)
    if not m:
        raise ValueError("no module header")
    name = m.group(1)

    inputs, outputs = [], []
    for direction, lo, hi, names in ():
        pass
    for seg in PORT_DECL_RE.findall(src):
        d, lo, hi, names = _split_decl(seg)
        port = _expand_ports(d, lo, hi, names)
        (outputs if d.lower() == "output" else inputs).extend(port)
    if not inputs or not outputs:
        raise ValueError("no input/output declarations found -- not a netlist")

    gates = []
    for inst in re.finditer(r"\b([A-Z][A-Za-z0-9_]*)\s+(\w+)\s*\(([^;]*?)\)\s*;", src):
        cell, iname, pins = inst.group(1), inst.group(2), inst.group(3)
        kind, _arity = _cell_kind(cell)
        pairs = re.findall(r"\.(\w+)\s*\(\s*([^)]*?)\s*\)", pins)
        if not pairs:
            continue
        out_net, in_nets = None, []
        for pin, net in pairs:
            net = net.strip()
            if pin.upper() in ("ZN", "Z", "Q", "Y"):
                out_net = net
            elif pin.upper() in ("A", "B", "A1", "A2", "A3", "A4"):
                in_nets.append(net)
        if out_net is None:
            raise ValueError(f"instance {iname} has no output pin")
        if not in_nets:
            raise ValueError(f"instance {iname} has no input pin")
        gates.append((out_net, kind, in_nets))

    # Plain `assign` lines coexist with cells: `assign one = 1'b1 ;` is a
    # constant output, not a gate.  Skipping these left nets declared but
    # undriven, and simulation raised KeyError on ctrl's `sign`.
    #
    # A non-constant body is an EXPRESSION, and it has to be expanded the same
    # way `parse_verilog` expands it -- through `_expand_into`, which handles
    # precedence and parentheses.  The first version emitted
    # `(lhs, "buf", [rhs])` with the whole expression text as if it were a net
    # name, so `assign n1 = a & b ;` produced the gate `n1 = buf("a & b")`.
    # Topological order then found no driver for the net `a & b` and reported
    # "combinational cycle detected" -- a topology error for an arithmetic
    # well-formedness problem. Nothing caught it because every circuit the
    # ATPG panel scored came from `fan_netlist()`, which emits cell instances;
    # the assign form is what a task author writes by hand.
    for lhs, rhs in re.findall(r"\bassign\s+(\S+)\s*=\s*([^;]+);", src):
        rhs = rhs.strip()
        if _is_const(rhs):
            gates.append((lhs, "buf", [rhs]))
        else:
            _expand_into(gates, set(), lhs, rhs)

    if not gates:
        raise ValueError("no cell instances found -- not a cell netlist")
    return Circuit(name, inputs, outputs, gates)
