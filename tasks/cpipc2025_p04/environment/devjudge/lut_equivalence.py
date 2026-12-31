#!/usr/bin/env python3
"""LUT-local equivalence for CPIPC 2025 Problem 4 (judge side).

The organiser's flow (yosys `equiv_make; equiv_simple`) gives every
equivalence point its own SAT problem and re-imports the whole input cone of
that point. On a design with few points between its registers and deep logic
that costs (points x design): 75 minutes on a 2.2 MB netlist, and more than
90 on four of the 25 designs.

This module proves the same statement another way. It pairs LUTs or regions
of LUTs in the mapped netlist with signals of the source netlist and proves
each pair exactly. Random simulation only *proposes* pairs. A proposal is
kept only if a proof passes. Three proofs, the cheapest first:

  1. over the LUT's inputs   The source cone of the paired signal, cut at the
     nodes the LUT reads, is evaluated on all 2**k input assignments, with any
     other leaf of that cone free. At most 64 patterns, no solver.
  2. over the leaves         The same cone, not cut, evaluated on every
     assignment of its leaves (at most 13). A mapper that uses don't-cares
     fills a LUT's table arbitrarily on input combinations its context never
     produces; proof 1 reads those as mismatches and this one does not.
  3. SAT                     The statement of proof 2 over a context of any
     size, handed to the SAT solver of the organiser's own yosys build: one
     small module per candidate pair.

Why that is enough. Let G be the source as a graph of AND nodes over the
leaves (the module inputs and the outputs of the GTP cells, which the task
requires to be left unchanged), and T the mapped netlist as a graph of LUTs
over the same leaves. If phi maps every signal of T to a literal of G such that

  * phi is the identity on the leaves, and
  * for every LUT of T, for every assignment to the leaves of the cone
    involved, the LUT's output equals G at phi(its output) when the LUT reads
    phi(its inputs),

then, by induction over T's topological order, every signal of T equals its
phi-image as a function of the leaves. (The induction step is the second
bullet: the LUT's inputs already equal their phi-images.) The equivalence
points of the organiser's flow are pairs (source signal, mapped signal):
inputs of the GTP cells, module outputs, wires that kept their name. Each is
proved by checking that its two signals have the same phi-image, literally.

The same induction applies to a region of LUTs. Expand any unpaired inputs
inside the region and prove its output against the source. Only a previously
proved pair can be a boundary of the region. Its polarity is part of the
pair: an input proved equal to the complement of a source node reads that
node inverted. Treating the boundary signals as independent covers every
possible leaf assignment. If that stronger proof fails, SAT uses the actual
functions of the boundary signals.

The source may contain LUT cells. Load the library models before the
source so that these cells have their defined logic functions.

What this module does not do is decide what an unfinished proof means. A point
left without a proof, a netlist that is not as described above, and an
assignment of the leaves on which a point's two signals differ are different
answers here (`proved=False` with or without `disproof`, or `Undecided`).
`judge.py`, which calls this module in the final scoring alone, accepts a
netlist only when every point is proved and rejects one on a difference it has
confirmed; on any other answer the organiser's own flow decides.

Only the standard library is needed, so this runs in the agent's container as
well as on the host.

Standalone, on two `write_json` dumps (see `FastEquivalence._dump`):
    lut_equivalence.py <gold.json> <gate.json> <top>
"""
import bisect
import json
import os
import random
import subprocess
import sys
import tempfile
import time
from functools import lru_cache

PATTERNS = 256                          # random leaf assignments a simulation word holds
MASK = (1 << PATTERNS) - 1                # one bit per pattern
CONST0, CONST1, FREE = -1, -2, -3       # bit ids for 1'b0, 1'b1 and an unconnected input
GATE_INPUTS = {"$_AND_": ("A", "B"), "$_OR_": ("A", "B"), "$_XOR_": ("A", "B"),
               "$_NOT_": ("A",), "$_MUX_": ("A", "B", "S")}
# `$mux (A, B, S)`, which the organiser's GTP_LUT6D model leaves behind, as a LUT3
MUX_AS_LUT3 = 0xCA                      # S ? B : A over {A, B, S}: 8'hca
MAX_TRIES = 24              # candidate pairs attempted per LUT output
MAX_CTX_TRIES = 4           # of those, how many get the second proof
MAX_SAT_CANDS = 4           # ... and how many reach the SAT solver
MAX_VARS = 10               # proof 1: variables (LUT inputs + other leaves)
MAX_CONE = 50000            # proof 1: source nodes walked
MAX_CTX_LEAVES = 13         # proof 2: leaves of the cone
MAX_CTX_CONE = 20000        # proof 2: source nodes
MAX_CTX_WORK = 300 << 13    # ... and 2**leaves * nodes, a few milliseconds per pair
MAX_SAT_CONE = 20000        # proof 3: source nodes in one context
MAX_SAT_LUTS = 2000         # ... and unpaired LUTs of the mapped netlist in one context
SAT_BATCH_BYTES = 128 * 1024 * 1024
SAT_BATCH_CONTEXTS = 1024
MAX_CONE_SEARCH = 2000     # proof 1, while searching wide signature hits
SEARCH_S = 2.0             # per LUT output, over all its remaining candidates
SEED = 0x2025


class Undecided(Exception):
    """The check cannot decide this netlist; in the final scoring the organiser's own
    flow then decides."""


@lru_cache(maxsize=128)
def _var_word(nvars, j):
    """Over 2**nvars patterns, the word of variable j: bit p is (p >> j) & 1."""
    x, block, period = 0, (1 << (1 << j)) - 1, 2 << j
    for s in range(1 << j, 1 << nvars, period):
        x |= block << s
    return x


def _lut_word(init, xs, mask):
    """The output of a LUT on a list of input words, one bit per pattern."""
    cur = [mask if (init >> m) & 1 else 0 for m in range(1 << len(xs))]
    for x in xs:                         # fold in I0 first (the low bit of the table index)
        nx = x ^ mask
        cur = [(c0 & nx) | (c1 & x) for c0, c1 in zip(cur[0::2], cur[1::2])]
    return cur[0]


def _binary(s):
    if type(s) is not str or (s and set(s) - {"0", "1"}):
        raise Undecided(f"a parameter that is not a binary string: {str(s)[:40]!r}")
    return int(s, 2) if s else 0


def _restrict_lut(pins, table):
    """Restrict a Boolean LUT to its connected signals and actual dependencies."""
    fixed = 0
    masks = {}
    for index, signal in enumerate(pins):
        if signal == CONST1:
            fixed |= 1 << index
        elif signal != CONST0:
            # Each unconnected pin can take either value independently.
            key = (signal, index if signal == FREE else None)
            masks[key] = masks.get(key, 0) | (1 << index)
    rows = [fixed]
    for mask in masks.values():
        rows += [row | mask for row in rows]
    values = [(table >> row) & 1 for row in rows]
    support = []
    reduced_rows = [0]
    for index, (signal, _) in enumerate(masks):
        bit = 1 << index
        if any(values[row] != values[row ^ bit] for row in range(len(values)) if not row & bit):
            support.append(signal)
            reduced_rows += [row | bit for row in reduced_rows]
    if not support:
        # Keep a one-input LUT to use the same RTLIL encoding as other tables.
        return [CONST0], 3 if values[0] else 0
    return support, sum(values[row] << index for index, row in enumerate(reduced_rows))


def _postorder(roots, kids):
    """`roots` and everything below them, children before parents. Raises
    Undecided on a cycle."""
    on_stack, done, out = set(), set(), []
    for root in roots:
        if root in done:
            continue
        on_stack.add(root)
        stack = [(root, kids(root), 0)]
        while stack:
            v, children, ci = stack[-1]
            if ci < len(children):
                stack[-1] = (v, children, ci + 1)
                w = children[ci]
                if w in on_stack:
                    raise Undecided("the netlist has a combinational loop")
                if w not in done:
                    on_stack.add(w)
                    stack.append((w, kids(w), 0))
            else:
                out.append(v)
                on_stack.discard(v)
                done.add(v)
                stack.pop()
    return out


class Design:
    """One flattened module as the organiser's yosys wrote it (`write_json`)."""

    def __init__(self, path, top):
        with open(path, "rb") as f:
            doc = json.loads(f.read())
        mods = doc.get("modules", {})
        if top not in mods:
            raise Undecided(f"module {top} is not in {os.path.basename(path)}")
        m = mods[top]
        self.raw = m
        self.index = {}
        self.raw_of = []                        # dense bit -> id in the file
        self.ports, self.cells, self.netnames = {}, {}, {}
        bit = self._bit
        for name, p in m.get("ports", {}).items():
            self.ports[name] = (p["direction"], [bit(b) for b in p["bits"]])
        for name, c in m.get("cells", {}).items():
            if c["type"] == "$scopeinfo":
                continue                       # flatten's metadata, not logic
            dirs = c.get("port_directions")
            if dirs is None:
                lib = mods.get(c["type"])
                if lib is not None:
                    dirs = {pn: pp["direction"] for pn, pp in lib.get("ports", {}).items()}
            if dirs is None:
                raise Undecided(f"cell {name}: no port directions for type {c['type']}")
            conns = {pn: [bit(b) for b in bs] for pn, bs in c.get("connections", {}).items()}
            for pn in dirs:
                conns.setdefault(pn, [])
            self.cells[name] = (c["type"], c.get("parameters", {}), conns, dirs)
        for name, n in m.get("netnames", {}).items():
            self.netnames[name] = [bit(b) for b in n["bits"]]
        self.nbits = len(self.index)

    def _bit(self, b):
        if type(b) is int:
            i = self.index.get(b)
            if i is None:
                i = len(self.index)
                self.index[b] = i
                self.raw_of.append(b)
            return i
        if b == "0":
            return CONST0
        if b == "1":
            return CONST1
        if b in ("x", "z"):
            return FREE
        raise Undecided(f"a connection bit of an unsupported kind: {b!r}")


class Gold:
    """The source as AND nodes over its leaves.

    Node b+1 is wire bit b (a leaf when nothing drives it), nodes beyond the
    bits are the terms of the OR, XOR, MUX gates and of the LUTs the source
    already holds, node 0 is constant 0. A literal is 2 * node + polarity.
    `build` lists the AND nodes in dependency order: evaluating them in that
    order never reads an unevaluated node."""

    def __init__(self, d):
        self.d = d
        nb = self.nbits = d.nbits
        self.fa, self.fb = [-1] * (nb + 1), [-1] * (nb + 1)
        self.driven = [False] * nb
        self.alias = {}                      # bit -> literal, for the output of a gate
        self.leaf_key = {}                   # bit -> ("in", port, i) | ("bb", cell, port, i)
        self.blackbox = {}                   # cell name -> (type, parameters, connections, directions)

        def drive(b, key):
            if b < 0:
                raise Undecided("a constant drives a port or a cell output")
            if self.driven[b]:
                raise Undecided(f"bit {b} is driven twice")
            self.driven[b] = True
            if key is not None:
                self.leaf_key[b] = key

        for pname, (direction, bits) in d.ports.items():
            if direction not in ("input", "output"):
                raise Undecided(f"port {pname} is {direction}")
            if direction == "input":
                for i, b in enumerate(bits):
                    drive(b, ("in", pname, i))
        # the cells that stay as they are: their outputs are leaves
        for name, (typ, params, conns, dirs) in d.cells.items():
            if typ in GATE_INPUTS or typ in ("$lut", "$mux"):
                continue                       # logic, built below
            if not typ.startswith("GTP_"):
                raise Undecided(f"cell {name} is of type {typ}")
            for pn, dr in dirs.items():
                if dr == "inout":
                    raise Undecided(f"cell {name}: pin {pn} is inout")
                if dr == "output":
                    for i, b in enumerate(conns.get(pn, [])):
                        drive(b, ("bb", name, pn, i))
            self.blackbox[name] = (typ, params, conns, dirs)
        self.n_leaves = len(self.leaf_key)

        gates = {}                           # output bit -> (type, A, B, S) as bit ids
        self.gate_out = {}                    # gate cell name -> its output bit
        for name, (typ, params, conns, dirs) in d.cells.items():
            if typ in GATE_INPUTS:
                y = conns["Y"]
                self.gate_out[name] = y[0]
                if len(y) != 1 or y[0] < 0:
                    raise Undecided("a gate output that is not one wire bit")
                if len(conns["A"]) != 1 or ("B" in conns and len(conns["B"]) != 1) \
                        or ("S" in conns and len(conns["S"]) != 1):
                    raise Undecided("a gate pin that is not one bit")
                drive(y[0], None)
                gates[y[0]] = (typ, conns["A"][0], conns.get("B", [CONST0])[0],
                               conns.get("S", [CONST0])[0])

        # Flattening the library models produces $lut or $mux cells.
        src_luts = {}                         # output bit -> (table, inputs as bit ids, I0 first)
        for name, (typ, params, conns, dirs) in d.cells.items():
            if typ not in ("$lut", "$mux"):
                continue
            if typ == "$mux":
                if _binary(params.get("WIDTH", "1")) != 1:
                    raise Undecided("a $mux wider than one bit in the source")
                a, init = conns.get("A", []) + conns.get("B", []) + conns.get("S", []), MUX_AS_LUT3
            else:
                init = _binary(params.get("LUT"))
                a = conns.get("A", [])
                if _binary(params.get("WIDTH")) != len(a) or not 1 <= len(a) <= 6:
                    raise Undecided("a $lut of an unexpected width in the source")
                if len(a) < 6 and init >> (1 << len(a)):
                    raise Undecided("a LUT table wider than its inputs, in the source")
            y = conns["Y"]
            if len(y) != 1 or y[0] < 0:
                raise Undecided("a LUT output that is not one wire bit")
            drive(y[0], None)
            src_luts[y[0]] = (init, a)
            self.gate_out[name] = y[0]

        def source(b):
            if b == CONST0:
                return 0
            if b == CONST1:
                return 1
            if b < 0 or not self.driven[b]:
                raise Undecided("an undriven or unconnected input of a combinational gate")
            return self.alias.get(b, 2 * (b + 1))

        self.build = []                       # AND nodes in the order they were defined

        def node(a, b):
            self.fa.append(a)
            self.fb.append(b)
            self.build.append(len(self.fa) - 1)
            return self.build[-1]

        def mux(a, b, s):                   # s ? b : a, as (A & ~S) | (B & S)
            if a == b:
                return a
            if a == 0 and b == 1:
                return s
            if a == 1 and b == 0:
                return s ^ 1
            return 2 * node(2 * node(a, s ^ 1) + 1, 2 * node(b, s) + 1) + 1

        def lut_tree(init, ins):            # a LUT's table over the literals `ins`, I0 first
            if not ins:
                return 1 if init & 1 else 0
            half = 1 << (len(ins) - 1)
            return mux(lut_tree(init & ((1 << half) - 1), ins[:-1]),
                       lut_tree(init >> half, ins[:-1]), ins[-1])

        # every gate and LUT after the ones it reads, so that `build` is a
        # dependency order: a node's fanins are always defined before it
        def reads(y):
            return gates[y][1:] if y in gates else src_luts[y][1]

        logic = list(gates) + [y for y in src_luts if y not in gates]
        for y in _postorder(logic, lambda y: [b for b in reads(y) if b in gates or b in src_luts]):
            if y not in gates:
                init, a = src_luts[y]
                self.alias[y] = lut_tree(init, [source(b) for b in a])
                continue
            typ, a, b, s = gates[y]
            la, lb, ls = source(a), source(b), source(s)
            if typ == "$_AND_":
                self.fa[y + 1], self.fb[y + 1] = la, lb
                self.build.append(y + 1)
            elif typ == "$_NOT_":
                self.alias[y] = la ^ 1
            elif typ == "$_OR_":             # Y = ~(~A & ~B)
                self.alias[y] = 2 * node(la ^ 1, lb ^ 1) + 1
            elif typ == "$_XOR_":            # Y = (A & ~B) | (~A & B)
                self.alias[y] = 2 * node(2 * node(la, lb ^ 1) + 1, 2 * node(la ^ 1, lb) + 1) + 1
            else:                            # $_MUX_: Y = (A & ~S) | (B & S)
                self.alias[y] = mux(la, lb, ls)
        self.nnodes = len(self.fa)

    def bit_lit(self, b):
        """The literal of a wire bit, or None if it is undriven."""
        if not self.driven[b]:
            return None
        return self.alias.get(b, 2 * (b + 1))

    def lit_of(self, b):
        """The literal a cell input or an output port reads."""
        if b == CONST0:
            return 0
        if b == CONST1:
            return 1
        if b >= 0:
            return self.bit_lit(b)
        return None                          # FREE: the organiser's flow leaves such a pin alone


class Gate:
    """The mapped netlist as LUTs over the leaves of `gold`."""

    def __init__(self, d, gold):
        self.d = d
        self.driver = [-1] * d.nbits          # bit -> LUT index, -1: not a LUT output
        self.phi = [None] * d.nbits           # bit -> literal of gold, once proved
        self.leaf_key = {}
        self.A, self.Y, self.init = [], [], []
        if d.ports.keys() != gold.d.ports.keys():
            raise Undecided("the module ports differ from the source")
        for pname, (direction, bits) in d.ports.items():
            gdir, gbits = gold.d.ports[pname]
            if direction != gdir or len(bits) != len(gbits):
                raise Undecided(f"port {pname} differs from the source")
            if direction == "input":
                for i, (b, gb) in enumerate(zip(bits, gbits)):
                    self._leaf(b, gold.bit_lit(gb), ("in", pname, i))
        kept = [n for n, c in d.cells.items() if c[0] not in ("$lut", "$mux")]
        if len(kept) != len(gold.blackbox) or set(kept) != gold.blackbox.keys():
            raise Undecided("the set of GTP cells differs from the source")
        for name, (typ, params, conns, dirs) in d.cells.items():
            if typ in ("$lut", "$mux"):
                self._lut(typ, params, conns)
                continue
            gtyp, gparams, gconns, gdirs = gold.blackbox[name]
            if (typ, params, dirs) != (gtyp, gparams, gdirs):
                raise Undecided(f"GTP cell {name} differs from the source")
            for pn, dr in dirs.items():
                if dr == "output":
                    gb = gconns.get(pn, [])
                    tb = conns.get(pn, [])
                    if len(gb) != len(tb):
                        raise Undecided(f"GTP cell {name}: pin {pn} changed width")
                    for i, (b, g) in enumerate(zip(tb, gb)):
                        self._leaf(b, gold.bit_lit(g), ("bb", name, pn, i))
        self.order, self.restricted_luts = self._dependency_order()

    def _dependency_order(self):
        def dependencies(lut):
            return [self.driver[bit] for bit in self.A[lut] if bit >= 0 and self.driver[bit] >= 0]

        try:
            return _postorder(range(len(self.A)), dependencies), 0
        except Undecided:
            # A connected pin can be inactive in INIT, including after
            # substitution of constants and tied pins. Keep the raw netlist
            # for structural checks and for replaying counterexamples.
            changed = 0
            for lut, (pins, table) in enumerate(zip(self.A, self.init)):
                restricted = _restrict_lut(pins, table)
                changed += restricted != (pins, table)
                self.A[lut], self.init[lut] = restricted
            return _postorder(range(len(self.A)), dependencies), changed

    def _leaf(self, b, lit, key):
        if b < 0 or lit is None:
            raise Undecided("a GTP cell output is not connected as in the source")
        if self.phi[b] is not None or self.driver[b] >= 0:
            raise Undecided(f"bit {b} is driven twice")
        self.phi[b] = lit
        self.leaf_key[b] = key

    def _lut(self, typ, params, conns):
        a, y = conns.get("A", []), conns.get("Y", [])
        if typ == "$mux":
            if _binary(params.get("WIDTH", "1")) != 1:
                raise Undecided("a $mux wider than one bit")
            a, init = a + conns.get("B", []) + conns.get("S", []), MUX_AS_LUT3
        else:
            init = _binary(params.get("LUT"))
            if _binary(params.get("WIDTH")) != len(a) or not 1 <= len(a) <= 6:
                raise Undecided("a $lut of an unexpected width")
            if len(a) < 6 and init >> (1 << len(a)):
                raise Undecided("a LUT table wider than its inputs")
        if len(y) != 1 or y[0] < 0:
            raise Undecided("a LUT output that is not one wire bit")
        if self.driver[y[0]] >= 0 or self.phi[y[0]] is not None:
            raise Undecided(f"bit {y[0]} is driven twice")
        self.driver[y[0]] = len(self.A)
        self.A.append(a)
        self.Y.append(y[0])
        self.init.append(init)


class FastEquivalence:
    def __init__(self, yosys, sim, lib, top, workdir, seed=SEED):
        self.yosys, self.sim, self.lib, self.top = yosys, sim, lib, top
        self.workdir, self.seed = workdir, seed
        self.stats = {}

    # ------------------------------------------------------------ the driver
    def run(self, design, output, deadline):
        """dict(proved, stage, stats). `proved` is True only if every
        equivalence point of the organiser's flow has a proof."""
        self.stats = {}
        t0 = time.time()
        try:
            os.makedirs(self.workdir, exist_ok=True)
            self.deadline = deadline
            self._dump(design, output)
            gold = Gold(Design(os.path.join(self.workdir, "gold.json"), self.top))
            gate = Gate(Design(os.path.join(self.workdir, "gate.json"), self.top), gold)
            self.stats.update(t_read=round(time.time() - t0, 1), luts=len(gate.A),
                              source_nodes=gold.nnodes, leaves=gold.n_leaves)
            if gate.restricted_luts:
                self.stats["luts_with_restricted_inputs"] = gate.restricted_luts
            self._simulate(gold, gate)
            self.stats["t_simulate"] = round(time.time() - t0, 1)
            unproven = self._pair(gold, gate)
            self.stats["t_total"] = round(time.time() - t0, 1)
            return dict(proved=not unproven, stage="lut_local", stats=self.stats,
                        disproof=getattr(self, "disproof", None))
        except Undecided as e:
            self.stats.update(why=str(e)[:200], t_total=round(time.time() - t0, 1))
            return dict(proved=False, stage="lut_local", stats=self.stats)

    def _left(self):
        left = self.deadline - time.time()
        if left <= 0:
            raise Undecided("out of time")
        return left

    def _dump(self, design, output):
        """Both netlists read by the organiser's yosys and written as JSON.
        Reading is the slow part, so the two run at the same time."""
        g, w = os.path.join(self.workdir, "gold.json"), os.path.join(self.workdir, "gate.json")
        sim, lib = (json.dumps(os.fspath(path), ensure_ascii=False) for path in (self.sim, self.lib))
        head = f"read_verilog -icells {sim}\nread_verilog -lib -nooverwrite {lib}\n"
        jobs = []
        for src, dst in ((design, g), (output, w)):
            ys = os.path.join(self.workdir, os.path.basename(dst)[:-5] + ".ys")
            with open(ys, "w", encoding="utf-8") as f:
                f.write(head + f"read_verilog -icells {json.dumps(os.fspath(src), ensure_ascii=False)}\n"
                        f"hierarchy -top {self.top}\nflatten\n"
                        f"write_json {json.dumps(dst, ensure_ascii=False)}\n")
            jobs.append((dst, subprocess.Popen([self.yosys, "-q", "-s", ys], cwd=self.workdir,
                                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)))
        left = self._left()
        for dst, proc in jobs:
            try:
                out, _ = proc.communicate(timeout=max(left, 1.0))
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.communicate()
                raise Undecided("reading the netlists timed out")
            if proc.returncode != 0 or not os.path.exists(dst):
                raise Undecided("yosys could not read both netlists: " + (out or "").strip()[-200:])

    # ------------------------------------------------------------ simulation
    def _simulate(self, gold, gate):
        f"""One word per signal: its value on {PATTERNS} random leaf assignments,
        the same assignment for a leaf on both sides. Proposes pairs only."""
        rng = random.Random(self.seed)
        words = {}
        for key in gold.leaf_key.values():
            if key not in words:
                words[key] = rng.getrandbits(PATTERNS)

        # ---- the source, in node order (which is dependency order)
        fa, fb = gold.fa, gold.fb
        gval = [0] * gold.nnodes
        lev = [0] * gold.nnodes
        for b, key in gold.leaf_key.items():
            gval[b + 1] = words[key]
        for n in gold.build:
            x, y = fa[n], fb[n]
            a, b = x >> 1, y >> 1
            lev[n] = (lev[a] if lev[a] > lev[b] else lev[b]) + 1
            gval[n] = (gval[a] ^ (MASK if x & 1 else 0)) & (gval[b] ^ (MASK if y & 1 else 0))
        self.gval, self.lev = gval, lev
        self.snode = sorted(range(gold.nnodes), key=gval.__getitem__)
        self.sval = [gval[n] for n in self.snode]

        # ---- the mapped netlist, in dependency order
        nb = gate.d.nbits
        value = [0] * (nb + 3)                       # a wire bit, 1'b0, 1'b1, unconnected
        value[nb + 1] = MASK
        value[nb + 2] = rng.getrandbits(PATTERNS)
        for b, key in gate.leaf_key.items():
            value[b] = words[key]
        A, Y, init = gate.A, gate.Y, gate.init
        for k in gate.order:
            value[Y[k]] = _lut_word(init[k], [value[b if b >= 0 else nb - 1 - b] for b in A[k]], MASK)
        self.tval = value

    def _hits(self, want):
        """Source nodes whose simulation word is `want`."""
        lo = bisect.bisect_left(self.sval, want)
        return self.snode[lo:bisect.bisect_right(self.sval, want)]

    # ------------------------------------------------------------ pairing
    def _pair(self, gold, gate):
        gd, td = gold.d, gate.d
        gname = {}                                        # (name, offset) -> source bit
        for name, bits in gd.netnames.items():
            for off, b in enumerate(bits):
                if b >= 0:
                    gname.setdefault((name, off), b)
        tnames = {}                                       # mapped bit -> names it kept
        for name, bits in td.netnames.items():
            gbits = gd.netnames.get(name)
            if gbits is None or len(gbits) != len(bits):
                continue
            for off, b in enumerate(bits):
                if b >= 0:
                    tnames.setdefault(b, []).append((name, off))

        lut_of, phi, A, Y = gate.driver, gate.phi, gate.A, gate.Y
        paired = named = checks = in_context = via_sat = searched = 0
        pending = {}                          # LUTs whose pairs go to the SAT solver
        tcell = {c[2]["Y"][0]: n for n, c in td.cells.items()      # LUT output -> its cell
                if c[0] in ("$lut", "$mux") and len(c[2].get("Y", [])) == 1}
        n_wire = gd.nbits + 1

        def ready(k):
            return all(b < 0 or phi[b] is not None for b in A[k])

        def local_match(k, candidates):
            nonlocal checks, in_context
            for n_try, gl in enumerate(candidates[:MAX_TRIES]):
                checks += 1
                if self._local(gold, gate, k, gl):
                    return gl
                if n_try < MAX_CTX_TRIES and self._local_in_context(gold, gate, k, gl):
                    in_context += 1
                    return gl
            return None

        for k in gate.order:
            self._left()
            y = Y[k]
            cands = []

            def add(gl):
                if gl is not None and gl not in cands:
                    cands.append(gl)

            # a wire that kept its name, then the gate the LUT's instance name
            # points at (`cell_2913_lut` replaces `cell_2913`), in both polarities
            for key in tnames.get(y, ()):
                add(gold.bit_lit(gname[key]))
            # `cell_2913_lut` (or `cell_2913_lut.lut1_cell`, once flattened)
            # replaces the source's `cell_2913`
            cn = tcell.get(y)
            if cn:
                cn = cn.split(".")[0]
                if cn.endswith("_lut") and cn[:-4] in gold.gate_out:
                    lit = gold.bit_lit(gold.gate_out[cn[:-4]])
                    add(lit)
                    add(None if lit is None else lit ^ 1)
            named += bool(cands)
            # random patterns propose the rest: a source node with the same
            # word, or with the complementary word
            v = self.tval[y]
            wide = False
            if v not in (0, MASK):
                hits = ([2 * n for n in self._hits(v)] + [2 * n + 1 for n in self._hits(v ^ MASK)])
                if len(hits) > MAX_TRIES:
                    wide = True
                    hits.sort(key=lambda l: l >> 1 >= n_wire)      # named wires before inner nodes
                for gl in hits:
                    add(gl)
            if not ready(k):
                pending[k] = cands[:MAX_SAT_CANDS]   # an input is still unproved
                continue
            match = local_match(k, cands)
            if match is None and wide:
                # many source nodes share that word (logic duplicated in the
                # source): the structurally matching one can be anywhere in
                # the list, so the rest is searched with a tight cone budget
                t_end = time.time() + SEARCH_S
                for gl in cands[MAX_TRIES:]:
                    if time.time() > t_end or time.time() > self.deadline:
                        break
                    checks += 1
                    if self._local(gold, gate, k, gl, MAX_CONE_SEARCH):
                        match = gl
                        searched += 1
                        break
            if match is not None:
                phi[y] = match
                paired += 1
            else:
                pending[k] = cands[:MAX_SAT_CANDS]

        # ---- what the first two proofs could not finish goes to the SAT
        # solver, in rounds: a LUT waits for the inputs it reads
        sat_s, rounds = 0.0, 0
        while pending:
            self._left()
            wave = []
            # Only the first wave has already tried the local proofs. Walk
            # deferred LUTs in dependency order so a match can unlock the
            # next LUT without building and solving another SAT instance.
            for k in list(pending):
                if not ready(k):
                    continue
                match = local_match(k, pending[k]) if rounds else None
                if match is None:
                    wave.append(k)
                else:
                    phi[Y[k]] = match
                    paired += 1
                    del pending[k]
            if not wave:
                break
            t = time.time()
            verdicts = self._sat_rest(gold, gate, wave, pending)
            sat_s += time.time() - t
            rounds += 1
            progress = False
            for k in wave:
                for gl in pending[k]:
                    if verdicts.get((k, gl)) is True:
                        phi[Y[k]] = gl
                        paired += 1
                        via_sat += 1
                        progress = True
                        break
                del pending[k]
            if not progress:
                break
        self.stats.update(luts_paired=paired, luts_with_a_kept_name=named, checks=checks,
                          luts_proven_over_leaves=in_context, luts_proven_by_sat=via_sat,
                          t_sat=round(sat_s, 1), sat_rounds=rounds, luts_found_by_search=searched)

        # ---- the organiser's equivalence points
        region = set()          # (LUT, source literal): the LUT proved equal to that
                                # literal together with the LUTs below it

        def points():
            """The organiser's equivalence points that are not proved yet."""
            bad = []

            def check(what, g, t):
                gl = gold.lit_of(g)
                if gl is None or self._lit_of(gate, t) != gl:
                    if not (t >= 0 and lut_of[t] >= 0 and (lut_of[t], gl) in region):
                        bad.append((what, g, t))

            for name, (typ, params, gconns, dirs) in gold.blackbox.items():
                tconns = td.cells[name][2]
                for pn, dr in dirs.items():
                    if dr != "input":
                        continue
                    gb, tb = gconns.get(pn, []), tconns.get(pn, [])
                    if len(gb) != len(tb):
                        raise Undecided(f"GTP cell {name}: pin {pn} changed width")
                    for i, (g, t) in enumerate(zip(gb, tb)):
                        if not (g == FREE and t == FREE):
                            check(f"GTP {name}.{pn}[{i}]", g, t)
            for pname, (direction, gbits) in gd.ports.items():
                if direction == "output":
                    for i, (g, t) in enumerate(zip(gbits, td.ports[pname][1])):
                        check(f"output {pname}[{i}]", g, t)
            for name, gbits in gd.netnames.items():
                tbits = td.netnames.get(name)
                if tbits is None or len(tbits) != len(gbits):
                    continue
                for i, (g, t) in enumerate(zip(gbits, tbits)):
                    if gold.lit_of(g) is None:
                        continue             # undriven on the source side: not a point
                    if t == FREE or (t >= 0 and lut_of[t] < 0 and phi[t] is None):
                        continue             # undriven on the mapped side: not a point
                    check(f"wire {name}[{i}]", g, t)
            return bad

        bad = points()

        # ---- a point whose mapped signal is a LUT that stayed unpaired: the
        # solver gets the point itself -- its source signal against the LUT and
        # the unpaired LUTs below it. Proved: the point is proved. Refuted: the
        # solver has an assignment of the leaves on which the two differ, and
        # that assignment is checked below without any of this module's model.
        todo = {}
        for what, g, t in bad:
            k = lut_of[t] if t >= 0 else -1
            gl = gold.lit_of(g)
            if k >= 0 and gl is not None:
                todo.setdefault(k, {}).setdefault(gl, (what, g, t))
        self.disproof = None
        cut_proofs = 0
        for layer in self._point_layers(gate, todo):
            # A proved region can serve as a boundary for any later layer.
            # Every distinct source literal required of a LUT needs its own proof.
            remaining = {}
            for k in layer:
                self._left()
                for gl in todo[k]:
                    if self._local_in_context(gold, gate, k, gl, cut=True):
                        region.add((k, gl))
                        cut_proofs += 1
                        if phi[Y[k]] is None:
                            phi[Y[k]] = gl
                            paired += 1
                    else:
                        remaining.setdefault(k, []).append(gl)
            if not remaining:
                continue
            t0 = time.time()
            verdicts = self._sat_rest(gold, gate, list(remaining), remaining, models=True)
            sat_s += time.time() - t0
            rounds += 1
            for k, literals in remaining.items():
                for gl in literals:
                    verdict = verdicts.get((k, gl))
                    if verdict is True:
                        region.add((k, gl))
                        if phi[Y[k]] is None:
                            phi[Y[k]] = gl
                            paired += 1
                            via_sat += 1
                    elif verdict and self.disproof is None:
                        what, g, t = todo[k][gl]
                        cex = self._confirm(gold, gate, k, (what, g, t, verdict))
                        if cex:
                            self.disproof = cex
            if self.disproof:
                break
        bad = points()
        self.stats.update(t_sat=round(sat_s, 1), sat_rounds=rounds, luts_paired=paired,
                          luts_proven_by_sat=via_sat, points_proven_by_cut=cut_proofs, points_unproven=len(bad),
                          points_unproven_examples=[b[0] for b in bad[:5]])
        return bad

    @staticmethod
    def _point_layers(gate, todo):
        """Group independent points, including dependencies through unnamed LUTs."""
        if not todo:
            return []
        layers = []
        depth = [0] * len(gate.A)
        for k in gate.order:
            level = max((depth[gate.driver[b]] for b in gate.A[k]
                         if b >= 0 and gate.driver[b] >= 0), default=0)
            if k in todo:
                if level == len(layers):
                    layers.append([])
                layers[level].append(k)
                level += 1
            depth[k] = level
        return layers

    # ------------------------------------------------------------ the solver
    def _sat_rest(self, gold, gate, luts, cands, models=False):
        """Proof 3: the statement of proof 2 over a context of any size,
        handed to the SAT solver of the organiser's yosys. One small module
        per candidate pair, each solved on its own. Returns
        {(LUT, literal): True} for the pairs that were proved; with `models`,
        a failed pair maps to the solver's assignment of its context's leaves."""
        verdicts = {}
        with tempfile.TemporaryDirectory(prefix="sat-", dir=self.workdir) as rest:
            batch, size = [], 0
            for k in luts:
                for c, gl in enumerate(cands[k]):
                    name = f"m{k}_{c}"
                    out = []
                    if not self._emit_context(gold, gate, k, gl, name, out):
                        continue
                    encoded = out[0].encode("utf-8") + b"\n"
                    if batch and (size + len(encoded) > SAT_BATCH_BYTES or len(batch) >= SAT_BATCH_CONTEXTS):
                        verdicts.update(self._sat_batch(gold, gate, rest, batch, models))
                        batch, size = [], 0
                    with open(os.path.join(rest, name + ".il"), "wb") as f:
                        f.write(encoded)
                    batch.append((k, gl, name))
                    size += len(encoded)
            if batch:
                verdicts.update(self._sat_batch(gold, gate, rest, batch, models))
        return verdicts

    def _sat_batch(self, gold, gate, rest, batch, models):
        script = []
        sat = "sat -prove-asserts -show-inputs"
        for _, _, name in batch:
            # Reset the design so that selection never walks earlier modules.
            command = f"{sat} -dump_json {name}.model.json" if models else sat
            script += ["design -reset", f"read_rtlil {name}.il", command]
        script_path = os.path.join(rest, "rest.ys")
        with open(script_path, "w", encoding="utf-8") as f:
            f.write("\n".join(script) + "\n")
        try:
            p = subprocess.run([self.yosys, "-s", "rest.ys"],
                               capture_output=True, text=True, timeout=self._left(), cwd=rest)
        except subprocess.TimeoutExpired:
            raise Undecided("the SAT solver ran out of time")
        sections = p.stdout.split("Executing SAT pass")[1:]
        if p.returncode != 0 or len(sections) != len(batch):
            raise Undecided("the SAT solver did not run as expected: "
                            + (p.stdout + p.stderr).strip()[-200:])
        verdicts = {}
        for (k, gl, name), sec in zip(batch, sections):
            if "no model found: SUCCESS!" in sec:
                verdicts[(k, gl)] = True
            else:
                verdicts[(k, gl)] = self._leaf_model(gold, gate, k, gl, name, rest) if models else None
            os.unlink(os.path.join(rest, name + ".il"))
            if models:
                model = os.path.join(rest, name + ".model.json")
                if os.path.isfile(model):
                    os.unlink(model)
        return verdicts

    def _leaf_model(self, gold, gate, k, gl, name, rest):
        """The solver's assignment of the context's leaves, {source node: 0/1}."""
        try:
            with open(os.path.join(rest, name + ".model.json"), encoding="utf-8") as f:
                model = json.load(f)
        except (OSError, ValueError):
            return None
        leaves = sorted(self._context(gold, gate, k, gl)[1])
        out = {}
        for sig in model.get("signal", []):
            nm = sig.get("name", "").lstrip("\\")    # `\i3` is printed as `i3`
            if nm[:1] == "i" and nm[1:].isdigit() and int(nm[1:]) < len(leaves):
                wave = sig.get("wave", "")           # its first character is the value
                if wave[:1] in "01":
                    out[leaves[int(nm[1:])]] = int(wave[0])
        return out or None

    # ------------------------------------------------------------ a counterexample, checked
    def _confirm(self, gold, gate, k, point):
        """The solver says LUT k differs from a source signal on some
        assignment of the leaves. Evaluate *both netlists as written* on that
        assignment -- each cell by its Verilog meaning, none of the graph
        above -- and return the point if they really differ there."""
        what, g, t, model = point
        y = gate.Y[k]
        assign = {}
        for node, v in model.items():
            key = gold.leaf_key.get(node - 1)
            if key is not None:
                assign[key] = v
        gv = self._raw_eval(gold.d, assign)
        tv = self._raw_eval(gate.d, assign)
        a = gv.get(gold.d.raw_of[g]) if g >= 0 else (None if g == FREE else int(g == CONST1))
        b = tv.get(gate.d.raw_of[y])
        if a is None or b is None or a == b:
            return None
        ones = sorted(f"{key[1]}.{key[2]}[{key[3]}]" if key[0] == "bb" else f"{key[1]}[{key[2]}]"
                      for key, v in assign.items() if v)
        return dict(point=what, lut=k, source_value=a, output_value=b,
                    leaves_set_to_1=len(ones), leaves_set_to_1_examples=ones[:12])

    @staticmethod
    def _raw_eval(d, assign):
        """Value of every net of a netlist under one assignment of the leaves
        (the module inputs and the GTP cells' outputs), read from the file
        as yosys wrote it: net ids as in the file, Verilog meaning of each
        cell, nothing of the graph above."""
        m, val = d.raw, {}
        cells = m.get("cells", {})

        def bit(b):
            if isinstance(b, int):
                return val.get(b)
            return 0 if b == "0" else (1 if b == "1" else None)

        def raw_lut(pins, table):
            # An unresolved pin may be in a feedback path. Consult the raw
            # table independently of the support reduction used in the proof.
            # Propagate a value only if every possible completion agrees.
            known, unknown = 0, 0
            for i, b in enumerate(pins):
                v = bit(b)
                if v is None:
                    unknown |= 1 << i
                else:
                    known |= v << i
            value = (table >> known) & 1
            if unknown:
                for row in range(1 << len(pins)):
                    if (row & ~unknown) == known and ((table >> row) & 1) != value:
                        return None
            return value

        for pname, p in m.get("ports", {}).items():
            if p["direction"] == "input":
                for i, b in enumerate(p["bits"]):
                    if isinstance(b, int):
                        val[b] = assign.get(("in", pname, i), 0)
        for name, c in cells.items():            # the GTP cells' outputs are leaves
            if c.get("type", "").startswith("GTP_"):
                conns, dirs = c.get("connections", {}), c.get("port_directions") or {}
                for pn in conns:
                    if dirs.get(pn) == "output":
                        for i, b in enumerate(conns[pn]):
                            if isinstance(b, int):
                                val[b] = assign.get(("bb", name, pn, i), 0)
        readers, queue = {}, []
        for name, c in cells.items():
            typ, conns = c.get("type"), c.get("connections", {})
            dirs = c.get("port_directions") or {}
            if typ == "$scopeinfo" or typ.startswith("GTP_"):
                continue
            missing = {b for pn, bs in conns.items() if dirs.get(pn) == "input"
                       for b in bs if isinstance(b, int) and b not in val}
            for b in missing:
                readers.setdefault(b, []).append(name)
            queue.append(name)
        while queue:
            name = queue.pop()
            c = cells[name]
            typ, conns = c["type"], c["connections"]
            y = conns["Y"][0]
            if y in val:
                continue
            if typ == "$lut":
                v = raw_lut(conns["A"], int(c["parameters"]["LUT"], 2))
            else:
                a = bit(conns["A"][0])
                b = bit(conns["B"][0]) if "B" in conns else 0
                if typ == "$_NOT_":
                    v = None if a is None else 1 - a
                elif typ in ("$_MUX_", "$mux"):
                    s = bit(conns["S"][0])
                    v = None if s is None and a != b else (b if s else a)
                else:
                    v = None if a is None or b is None else {
                        "$_AND_": a & b, "$_OR_": a | b, "$_XOR_": a ^ b}[typ]
            if v is not None:
                val[y] = v
                queue.extend(readers.get(y, ()))
        return val

    @staticmethod
    def _lit_of(gate, b):
        """The literal of gold a mapped signal has been proved equal to."""
        if b == CONST0:
            return 0
        if b == CONST1:
            return 1
        if b >= 0:
            return gate.phi[b]
        return None

    # ------------------------------------------------------------ proof 1
    def _local(self, gold, gate, k, g_lit, cone_cap=MAX_CONE):
        """Over the LUT's inputs and any other leaf of the cone. False means
        "not proved here", never "not equivalent"."""
        inputs, nodes = [], {}              # input -> (variable, inverted)
        for b in gate.A[k]:
            if b == CONST0:
                inputs.append((-1, 0))
            elif b == CONST1:
                inputs.append((-1, 1))
            elif b >= 0 and gate.phi[b] is not None:
                lit = gate.phi[b]            # the input reads this node, possibly inverted
                n = lit >> 1
                if n not in nodes:
                    nodes[n] = len(nodes)
                inputs.append((nodes[n], lit & 1))
            else:
                return False                 # an unproved, unconnected or undriven input
        fa, fb = gold.fa, gold.fb
        g = g_lit >> 1
        order, extra, stack, seen = [], {}, [g], {g}
        while stack:
            n = stack.pop()
            if n in nodes or n == 0:
                continue
            if fa[n] < 0:                    # a leaf the LUT does not read: it stays free
                if n not in extra:
                    extra[n] = len(nodes) + len(extra)
                    if len(nodes) + len(extra) > MAX_VARS:
                        return False
                continue
            if len(order) >= cone_cap:
                return False
            order.append(n)
            for f in (fa[n], fb[n]):
                m = f >> 1
                if m not in seen:
                    seen.add(m)
                    stack.append(m)
        nvar = len(nodes) + len(extra)
        ALL = (1 << (1 << nvar)) - 1
        val = {n: _var_word(nvar, j) for j, n in enumerate(nodes)}
        for n, j in extra.items():
            val[n] = _var_word(nvar, j)
        val[0] = 0
        order.sort(key=self.lev.__getitem__)      # fanins before the nodes that read them
        for n in order:
            x, y = fa[n], fb[n]
            val[n] = ((val[x >> 1] ^ (ALL if x & 1 else 0)) &
                      (val[y >> 1] ^ (ALL if y & 1 else 0)))
        out = val[g] ^ (ALL if g_lit & 1 else 0)
        init, exp = gate.init[k], 0
        for p in range(1 << nvar):
            idx = 0
            for i, (v, c) in enumerate(inputs):
                idx |= (c if v < 0 else ((p >> v) & 1) ^ c) << i
            if (init >> idx) & 1:
                exp |= 1 << p
        return out == exp

    # ------------------------------------------------------------ proof 2
    def _local_in_context(self, gold, gate, k, g_lit, *, cut=False):
        """Exhaust all assignments to the leaves or to a proved boundary."""
        ctx = self._context(gold, gate, k, g_lit, cut=cut)
        if ctx is None:
            return False
        cone, leaves, _, luts = ctx
        if len(leaves) > MAX_CTX_LEAVES or (1 << len(leaves)) * (len(cone) + len(luts)) > MAX_CTX_WORK:
            return False
        fa, fb = gold.fa, gold.fb
        mask = (1 << (1 << len(leaves))) - 1
        val = {n: _var_word(len(leaves), j) for j, n in enumerate(sorted(leaves))}
        val[0] = 0

        def word(lit):
            return val[lit >> 1] ^ (mask if lit & 1 else 0)

        for n in cone:
            val[n] = word(fa[n]) & word(fb[n])
        mapped = {}
        for lut in [*luts, k]:
            pins = []
            for b in gate.A[lut]:
                lit = self._lit_of(gate, b)
                pins.append(word(lit) if lit is not None else mapped[gate.driver[b]])
            mapped[lut] = _lut_word(gate.init[lut], pins, mask)
        return mapped[k] == word(g_lit)

    # ------------------------------------------------------------ proof 3
    def _context(self, gold, gate, k, g_lit, *, cut=False):
        """What a check of LUT k against `g_lit` has to cover:
        (cone, leaves, inputs, luts). `cone` is the source cone of `g_lit` and
        of the signals LUT k reads, down to the leaves; `inputs` says, for each
        input of LUT k, whether it reads a paired source literal, a constant,
        or another LUT that is not paired -- those LUTs are `luts`, in
        dependency order. None if that cannot be built."""
        fa, fb = gold.fa, gold.fb
        need, inputs, luts, done = [g_lit >> 1], [], [], set()

        def resolve(b):
            if b < 0:
                return ("c", 0) if b == CONST0 else (("c", 1) if b == CONST1 else None)
            if gate.phi[b] is not None:
                need.append(gate.phi[b] >> 1)
                return ("lit", gate.phi[b])
            k2 = gate.driver[b]
            if k2 < 0 or len(done) > MAX_SAT_LUTS:
                return None
            expand(k2)
            return ("lut", k2)

        def expand(k2):
            if k2 in done:
                return
            done.add(k2)
            if all(resolve(b) is not None for b in gate.A[k2]):
                luts.append(k2)              # after the LUTs it reads
            else:
                raise Undecided("a LUT reads an unproved signal that is not a LUT")

        try:
            for b in gate.A[k]:
                r = resolve(b)
                if r is None:
                    return None
                inputs.append(r)
        except Undecided:
            return None
        # Only already-proved literals were appended after the target. Their
        # underlying nodes are shared variables, including for inverted uses.
        leaves = set(need[1:]) - {0} if cut else set()
        cone, stack, seen = [], list(dict.fromkeys(need)), set(need)
        while stack:
            if cut and len(leaves) > MAX_CTX_LEAVES:
                return None
            n = stack.pop()
            if n in leaves or fa[n] < 0:
                if n:
                    leaves.add(n)
                continue
            cone.append(n)
            if len(cone) > MAX_SAT_CONE:
                return None
            for f in (fa[n], fb[n]):
                m = f >> 1
                if m not in seen:
                    seen.add(m)
                    stack.append(m)
        cone.sort(key=self.lev.__getitem__)
        return cone, leaves, inputs, luts

    def _emit_context(self, gold, gate, k, g_lit, name, out):
        """Write one module to `out`, in RTLIL: the source cone of `g_lit` and
        of the signals LUT k has been paired with, the LUT itself (and any
        unpaired LUT it reads), and an assertion that the two agree. False if
        the context cannot be built or is too large."""
        ctx = self._context(gold, gate, k, g_lit)
        if ctx is None:
            return False
        cone, leaves, inputs, luts = ctx
        fa, fb = gold.fa, gold.fb
        wires, cells, connects, inv = [], [], [], set()
        node_wire = {}
        for j, n in enumerate(sorted(leaves)):
            wires.append(f"  wire input 1 \\i{j}")
            node_wire[n] = f"\\i{j}"
        wires += ["  wire \\zero", "  wire \\one"]
        connects += ["  connect \\zero 1'0", "  connect \\one 1'1"]

        def wire_of(lit):
            """The wire carrying a source literal; an inverter is added when needed."""
            node, pol = lit >> 1, lit & 1
            if node == 0:
                return "\\one" if pol else "\\zero"
            if not pol:
                return node_wire[node]
            if node not in inv:
                inv.add(node)
                wires.append(f"  wire \\q{node}")
                cells.extend([f"  cell $_NOT_ \\inv{node}", f"    connect \\A {node_wire[node]}",
                              f"    connect \\Y \\q{node}", "  end"])
            return f"\\q{node}"

        for n in cone:
            wires.append(f"  wire \\n{n}")
            node_wire[n] = f"\\n{n}"
        for n in cone:
            cells += [f"  cell $_AND_ \\c{n}", f"    connect \\A {wire_of(fa[n])}",
                      f"    connect \\B {wire_of(fb[n])}", f"    connect \\Y \\n{n}", "  end"]

        def lut_cell(k2, out_wire):
            pins = []
            for i, r in enumerate(self._context_inputs(gold, gate, k2, wire_of)):
                wires.append(f"  wire \\x{k2}_{i}")
                connects.append(f"  connect \\x{k2}_{i} {r}")
                pins.append(f"\\x{k2}_{i}")
            n_in = len(pins)
            wires.append(f"  wire {out_wire}")
            return ([f"  cell $lut \\lut{k2}", f"    parameter \\WIDTH {n_in}",
                     f"    parameter \\LUT {(1 << n_in)}'{format(gate.init[k2], '0%db' % (1 << n_in))}",
                     "    connect \\A " + (pins[0] if n_in == 1 else "{ " + " ".join(reversed(pins)) + " }"),
                     f"    connect \\Y {out_wire}", "  end"])

        for k2 in luts:                      # dependency order: inputs come first
            cells += lut_cell(k2, f"\\g{k2}")
        pins = []
        for i, r in enumerate(inputs):
            wires.append(f"  wire \\x{i}")
            connects.append(f"  connect \\x{i} {self._input_wire(r, wire_of)}")
            pins.append(f"\\x{i}")
        n_in = len(pins)
        wires += ["  wire \\t", "  wire \\e"]
        cells += ([f"  cell $lut \\lut", f"    parameter \\WIDTH {n_in}",
                   f"    parameter \\LUT {(1 << n_in)}'{format(gate.init[k], '0%db' % (1 << n_in))}",
                   "    connect \\A " + (pins[0] if n_in == 1 else "{ " + " ".join(reversed(pins)) + " }"),
                   "    connect \\Y \\t", "  end",
                   "  cell $eq \\eq", "    parameter \\A_SIGNED 0", "    parameter \\B_SIGNED 0",
                   "    parameter \\A_WIDTH 1", "    parameter \\B_WIDTH 1", "    parameter \\Y_WIDTH 1",
                   "    connect \\A \\t", f"    connect \\B {wire_of(g_lit)}", "    connect \\Y \\e", "  end",
                   "  cell $assert \\as", "    connect \\A \\e", "    connect \\EN 1'1", "  end"])
        out.append("\n".join([f"module \\{name}"] + wires + cells + connects + ["end"]))
        return True

    def _context_inputs(self, gold, gate, k2, wire_of):
        """Wires carrying what LUT k2 reads, given how `_context` classified
        them (it visited k2 just before)."""
        pins = []
        for b in gate.A[k2]:
            if b < 0:
                pins.append(self._input_wire(("c", 0) if b == CONST0 else ("c", 1), wire_of))
            elif gate.phi[b] is not None:
                pins.append(wire_of(gate.phi[b]))
            else:
                pins.append(f"\\g{gate.driver[b]}")
        return pins

    @staticmethod
    def _input_wire(r, wire_of):
        if r[0] == "c":
            return "\\one" if r[1] else "\\zero"
        return wire_of(r[1]) if r[0] == "lit" else f"\\g{r[1]}"


def main():
    gold_json, gate_json, top = sys.argv[1:4]
    t0 = time.time()
    gold = Gold(Design(gold_json, top))
    gate = Gate(Design(gate_json, top), gold)
    print(f"gold: {len(gold.d.cells)} cells -> {gold.nnodes} nodes, {gold.n_leaves} leaves; "
          f"gate: {len(gate.A)} LUTs   ({time.time() - t0:.1f}s)")
    fe = FastEquivalence(os.environ.get("CPIPC25P4_YOSYS", "yosys"), "", "", top,
                         os.environ.get("LUTCEC_WORK", "."))
    fe.deadline = time.time() + 3600
    fe._simulate(gold, gate)
    bad = fe._pair(gold, gate)
    print(json.dumps(fe.stats, ensure_ascii=False))
    print("PROVED" if not bad else f"UNPROVEN points: {len(bad)}", f"({time.time() - t0:.1f}s)")


if __name__ == "__main__":
    main()
