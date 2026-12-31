"""Adapter and formal ECO patch verifier for ICCAD 2021 Problem A.

Problem A: Functional ECO with Behavioral Change Guidance (Cadence).
Given R1.v, R2.v, and G1.v, a submission outputs patch.v containing flat
combinational module `top_eco` composed of primitive gates
{and, nand, or, nor, xor, xnor, not, buf}, continuous wire/constant
assignments (`assign`, per Q&A A1/A4), and constants {1'b0, 1'b1}.

Applying `top_eco` to `G1.v` per Section 4.4, Section 4.5, Section 6.2
(Table 5 / Figure 3), and official Q&A A1/A4/A5/A7/A8/A10-A14:
  1. Every output bit `s` of `top_eco` disconnects `s` from its original
     driver in `G1.v` (whether primary input, gate output, or assign LHS)
     and drives all post-ECO fanouts of `s` (including primary outputs).
  2. Every input bit of `top_eco` ending with `_in` (either scalar/escaped
     `<s_name>_in` or bus port `<vec>_in[k]`) connects to the pre-ECO
     original driver of `s` in `G1.v`.
  3. Every other input bit `u` of `top_eco` connects to the post-ECO
     signal `u` in `G1.v` (and `u` cannot simultaneously be an output bit
     of `top_eco` without the `_in` suffix).
  4. Patch cost (Section 5.3 & Q&A A12):
       cost = number_of_wires + sum(num_inputs(g) - 2) + number_of_constants
     where `number_of_wires` counts all distinct signal bits in `top_eco`
     (inputs, outputs, declared wires/buses, and implicit scalar wires),
     `num_inputs(not/buf) - 2 = -1`, `num_inputs(k-input gate) - 2 = k - 2`,
     and `number_of_constants` in {0, 1, 2} counts distinct constants used
     among {1'b0, 1'b1}.
  5. Patched `G1` must be acyclic, combinational, and formally equivalent
     to `R2.v` under Yosys + ABC `cec`.
"""

from collections import deque
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile

ROOT = "/opt/eda-benchmark/evidence"
BASE = os.path.join(ROOT, "work/bench/iccad2021a")

HOST_JUDGE_TOOLS = Path(
    "/eda-judge-tools"
)

ALLOWED_PRIMS = frozenset({"and", "nand", "or", "nor", "xor", "xnor", "not", "buf"})
UNARY_PRIMS = frozenset({"not", "buf"})
CONSTANTS = frozenset({"1'b0", "1'b1"})
CONTROL_TIMEOUT_S = 30

_TOKEN_RE = re.compile(
    r"""
    (?P<WS>\s+)
  | (?P<COMMENT>//[^\n]*|/\*.*?\*/)
  | (?P<ESC>\\\S+)
  | (?P<CONST>1'[bB][01])
  | (?P<INT>\d+)
  | (?P<ID>[A-Za-z_][A-Za-z0-9_$]*)
  | (?P<SYM>[(),;:\[\]=])
  | (?P<BAD>.)
    """,
    re.VERBOSE | re.DOTALL,
)


def _err(status, detail):
    return {
        "status": status,
        "objective": None,
        "legal": False if status == "INVALID" else None,
        "spec_constraint_valid": False if status == "INVALID" else None,
        "detail": detail,
    }


def _find_yosys_abc():
    """Locate (yosys_cmd, abc_cmd, env) inside container or on host."""
    env = dict(os.environ)
    y_env = os.environ.get("YOSYS")
    a_env = os.environ.get("ABC")
    y_bin = shutil.which(y_env or "yosys") or (
        "/eda-judge-tools/bin/yosys" if os.path.isfile("/eda-judge-tools/bin/yosys") else None
    )
    a_bin = shutil.which(a_env or "yosys-abc") or (
        "/eda-judge-tools/bin/yosys-abc" if os.path.isfile("/eda-judge-tools/bin/yosys-abc") else None
    )
    if y_bin and a_bin:
        return [y_bin], [a_bin], env

    ld = HOST_JUDGE_TOOLS / "bin/ld-linux-x86-64.so.2"
    libdir = HOST_JUDGE_TOOLS / "lib"
    y_exec = HOST_JUDGE_TOOLS / "libexec/yosys"
    a_exec = HOST_JUDGE_TOOLS / "libexec/yosys-abc"
    share = HOST_JUDGE_TOOLS / "share/yosys"
    if ld.is_file() and y_exec.is_file() and a_exec.is_file():
        env["YOSYS_DATDIR"] = str(share)
        return (
            [str(ld), "--library-path", str(libdir), str(y_exec)],
            [str(ld), "--library-path", str(libdir), str(a_exec)],
            env,
        )
    return None, None, env


def _resolve_case_files(case):
    cid = case["id"]
    r1 = case.get("input") or os.path.join(BASE, cid, "r1.v")
    r2 = case.get("input_r2") or os.path.join(BASE, cid, "r2.v")
    g1 = case.get("input_g1") or os.path.join(BASE, cid, "g1.v")
    if not os.path.isabs(r1) and not os.path.isfile(r1):
        r1 = os.path.join(BASE, cid, "r1.v")
    if not os.path.isabs(r2) and not os.path.isfile(r2):
        r2 = os.path.join(BASE, cid, "r2.v")
    if not os.path.isabs(g1) and not os.path.isfile(g1):
        g1 = os.path.join(BASE, cid, "g1.v")
    return r1, r2, g1


def _tokenize(text):
    tokens = []
    for m in _TOKEN_RE.finditer(text):
        kind = m.lastgroup
        val = m.group()
        if kind in ("WS", "COMMENT"):
            continue
        if kind == "BAD":
            raise ValueError(f"unsupported character/syntax {val!r}")
        if kind == "ESC":
            # An escaped literal-looking wire name is still a wire.
            tokens.append(("ID", val if val[1:] in CONSTANTS else val[1:]))
        elif kind == "CONST":
            tokens.append(("CONST", "1'b" + val[-1]))
        elif kind == "INT":
            tokens.append(("INT", int(val)))
        else:
            tokens.append((kind, val))
    return tokens


def _bit_range(msb, lsb):
    if msb >= lsb:
        return list(range(msb, lsb - 1, -1))
    return list(range(msb, lsb + 1))


def _parse_netlist(text, expected_module, strict_patch=False):
    """Parse flat combinational Verilog netlist (`top` or `top_eco`)."""
    toks = _tokenize(text)
    n = len(toks)
    pos = 0

    def peek(offset=0):
        idx = pos + offset
        return toks[idx] if idx < n else ("EOF", None)

    def eat(kind=None, val=None):
        nonlocal pos
        tk, tv = peek()
        if kind is not None and tk != kind:
            raise ValueError(f"expected {kind}, got {tk} ({tv!r})")
        if val is not None and tv != val:
            raise ValueError(f"expected {val!r}, got {tv!r}")
        pos += 1
        return tv

    eat("ID", "module")
    mod_name = eat("ID")
    if mod_name != expected_module:
        raise ValueError(f"module name must be {expected_module!r}, got {mod_name!r}")
    eat("SYM", "(")
    header_ports = []
    if peek() != ("SYM", ")"):
        while True:
            header_ports.append(eat("ID"))
            if peek() == ("SYM", ","):
                eat("SYM", ",")
            else:
                break
    eat("SYM", ")")
    eat("SYM", ";")

    vectors = {}       # base_name -> (msb, lsb, [f"{base}[i]", ...])
    input_ports = []   # list of (port_id, [bits])
    output_ports = []  # list of (port_id, [bits])
    input_bits = []
    output_bits = []
    declared_wires = set()
    referenced_bits = set()
    constants_used = set()
    gates = []         # list of (prim_lower, inst_name, out_bit, [in_bits_or_consts])
    assigns = []       # list of (lhs_bit, rhs_bit_or_const)

    def parse_opt_range():
        if peek() == ("SYM", "["):
            eat("SYM", "[")
            msb = eat("INT")
            eat("SYM", ":")
            lsb = eat("INT")
            eat("SYM", "]")
            return (msb, lsb)
        return None

    def register_decl(name, rng):
        if rng is not None:
            msb, lsb = rng
            bits = [f"{name}[{b}]" for b in _bit_range(msb, lsb)]
            if name in vectors:
                if vectors[name][:2] != (msb, lsb):
                    raise ValueError(f"conflicting bus width for {name!r}")
            else:
                if name in declared_wires:
                    raise ValueError(f"{name!r} declared as both scalar and vector")
                vectors[name] = (msb, lsb, bits)
            declared_wires.update(bits)
            return bits
        else:
            if name in vectors:
                # Re-declaring a vector without range is invalid in Verilog; if already vector, error
                raise ValueError(f"vector {name!r} redeclared as scalar")
            declared_wires.add(name)
            return [name]

    def parse_expr(allow_const=True, allow_slice=False):
        tk, tv = peek()
        if tk == "CONST":
            if not allow_const:
                raise ValueError(f"constant {tv} cannot be driven as an output")
            eat("CONST")
            constants_used.add(tv)
            return [tv]
        name = eat("ID")
        if peek() == ("SYM", "["):
            eat("SYM", "[")
            idx1 = eat("INT")
            if peek() == ("SYM", ":"):
                if not allow_slice:
                    raise ValueError(f"slice on {name!r} not allowed in gate port")
                eat("SYM", ":")
                idx2 = eat("INT")
                eat("SYM", "]")
                if name not in vectors:
                    raise ValueError(f"slice on undeclared vector {name!r}")
                valid_set = set(vectors[name][2])
                bits = [f"{name}[{b}]" for b in _bit_range(idx1, idx2)]
                for b in bits:
                    if b not in valid_set:
                        raise ValueError(f"bit {b!r} out of declared range for {name!r}")
                referenced_bits.update(bits)
                return bits
            eat("SYM", "]")
            bit = f"{name}[{idx1}]"
            if name in vectors:
                if bit not in vectors[name][2]:
                    raise ValueError(f"bit {bit!r} out of declared range for {name!r}")
            elif strict_patch:
                raise ValueError(f"indexed bit {bit!r} requires vector declaration or escaped identifier \\{bit} ")
            referenced_bits.add(bit)
            return [bit]
        if name in vectors:
            if not allow_slice:
                if len(vectors[name][2]) != 1:
                    raise ValueError(f"multi-bit vector {name!r} connected to 1-bit gate pin")
            bits = list(vectors[name][2])
            referenced_bits.update(bits)
            return bits
        referenced_bits.add(name)
        return [name]

    input_port_names = set()
    output_port_names = set()

    while peek() != ("ID", "endmodule"):
        tk, tv = peek()
        if tk == "EOF":
            raise ValueError("unexpected EOF before endmodule")
        if tk == "SYM" and tv == ";":
            eat("SYM", ";")
            continue
        kw = eat("ID")
        if kw in ("input", "output", "wire"):
            rng = parse_opt_range()
            names = [eat("ID")]
            while peek() == ("SYM", ","):
                eat("SYM", ",")
                names.append(eat("ID"))
            eat("SYM", ";")
            for nm in names:
                bits = register_decl(nm, rng)
                if kw == "input":
                    if nm in input_port_names or nm in output_port_names:
                        raise ValueError(f"duplicate port declaration {nm!r}")
                    input_port_names.add(nm)
                    input_ports.append((nm, bits))
                    input_bits.extend(bits)
                elif kw == "output":
                    if nm in output_port_names or nm in input_port_names:
                        raise ValueError(f"duplicate port declaration {nm!r}")
                    output_port_names.add(nm)
                    output_ports.append((nm, bits))
                    output_bits.extend(bits)
        elif kw == "assign":
            lhs_bits = parse_expr(allow_const=False, allow_slice=True)
            eat("SYM", "=")
            rhs_bits = parse_expr(allow_const=True, allow_slice=True)
            eat("SYM", ";")
            if len(lhs_bits) != len(rhs_bits):
                raise ValueError(f"assign width mismatch ({len(lhs_bits)} vs {len(rhs_bits)})")
            for lb, rb in zip(lhs_bits, rhs_bits):
                assigns.append((lb, rb))
        elif kw.lower() in ALLOWED_PRIMS:
            prim = kw.lower()
            inst_name = ""
            if peek()[0] == "ID":
                inst_name = eat("ID")
            eat("SYM", "(")
            out_expr = parse_expr(allow_const=False, allow_slice=False)
            if len(out_expr) != 1:
                raise ValueError(f"gate {inst_name or prim} output must be 1 bit")
            in_exprs = []
            while peek() == ("SYM", ","):
                eat("SYM", ",")
                arg = parse_expr(allow_const=True, allow_slice=False)
                if len(arg) != 1:
                    raise ValueError(f"gate {inst_name or prim} input must be 1 bit")
                in_exprs.append(arg[0])
            eat("SYM", ")")
            eat("SYM", ";")
            if prim in UNARY_PRIMS:
                if len(in_exprs) != 1:
                    raise ValueError(f"primitive {prim!r} requires exactly 1 input, got {len(in_exprs)}")
            else:
                if len(in_exprs) < 2:
                    raise ValueError(f"primitive {prim!r} requires at least 2 inputs, got {len(in_exprs)}")
            gates.append((prim, inst_name, out_expr[0], in_exprs))
        else:
            raise ValueError(f"disallowed Verilog keyword or cell type {kw!r}")

    eat("ID", "endmodule")
    while peek() == ("SYM", ";"):
        eat("SYM", ";")
    if peek()[0] != "EOF":
        raise ValueError(f"unexpected trailing content starting with {peek()[1]!r}")

    declared_port_names = input_port_names | output_port_names
    if set(header_ports) != declared_port_names or len(header_ports) != len(declared_port_names):
        raise ValueError("module header port list must match declared input/output ports 1-to-1")

    all_wires = declared_wires | referenced_bits
    if strict_patch:
        instances = [name for _, name, _, _ in gates if name]
        if len(set(instances)) != len(instances) or set(instances) & (all_wires | set(vectors)):
            raise ValueError("gate instance names must be unique and distinct from signal names")
        ports = input_bits + output_bits
        if len(ports) != len(set(ports)):
            raise ValueError("overlapping patch port bits")
    return {
        "module": mod_name,
        "header_ports": header_ports,
        "vectors": vectors,
        "input_ports": input_ports,
        "output_ports": output_ports,
        "input_bits": input_bits,
        "output_bits": output_bits,
        "all_wires": all_wires,
        "constants": constants_used,
        "gates": gates,
        "assigns": assigns,
    }


def _resolve_patch_input_target(port_name, bit_name):
    """Return (is_pre_eco, target_bit_in_g1) for an input bit of `top_eco`."""
    if port_name.endswith("_in"):
        base_port = port_name[:-3]
        if not base_port:
            raise ValueError(f"invalid _in port name {port_name!r}")
        if bit_name == port_name:
            return True, base_port
        # Vector port e.g. `a_in[3]` -> `a[3]`
        suffix = bit_name[len(port_name):]
        return True, base_port + suffix
    if bit_name.endswith("_in"):
        return True, bit_name[:-3]
    return False, bit_name


def _validate_and_apply_patch(g1_net, patch_net):
    """Validate `top_eco`, compute exact patch cost, and build patched `top` Verilog."""
    g1_signals = set(g1_net["all_wires"])
    patch_in_set = set(patch_net["input_bits"])
    patch_out_set = set(patch_net["output_bits"])

    if not patch_out_set:
        raise ValueError("top_eco must declare at least one output port")
    if patch_in_set & patch_out_set:
        overlap = sorted(patch_in_set & patch_out_set)[0]
        raise ValueError(f"signal {overlap!r} is both input and output without _in suffix")

    # Validate output targets in G1
    for p_nm, bits in patch_net["output_ports"]:
        if p_nm.endswith("_in"):
            raise ValueError(f"patch output port {p_nm!r} must not end with _in")
        for b in bits:
            if b.endswith("_in"):
                raise ValueError(f"patch output bit {b!r} must not end with _in")
            if b not in g1_signals:
                raise ValueError(f"patch output {b!r} does not exist in G1.v")

    # Validate input targets in G1
    patch_in_map = {}  # bit_in_patch -> (is_pre_eco, target_bit_in_g1)
    for p_nm, bits in patch_net["input_ports"]:
        for b in bits:
            is_pre, g1_bit = _resolve_patch_input_target(p_nm, b)
            if g1_bit not in g1_signals:
                raise ValueError(f"patch input {b!r} targets {g1_bit!r}, which does not exist in G1.v")
            if not is_pre and g1_bit in patch_out_set:
                raise ValueError(
                    f"patch input {b!r} is also patched as an output; use {b}_in for pre-ECO support"
                )
            patch_in_map[b] = (is_pre, g1_bit)

    # Check single-driver, no-input-driven, no-floating-fanin, and acyclicity inside top_eco
    patch_drivers = {}  # bit -> list of fanin bits
    for prim, inst, out_b, in_bs in patch_net["gates"]:
        if out_b in patch_in_set:
            raise ValueError(f"gate {inst or prim} drives patch input port {out_b!r}")
        if out_b in patch_drivers:
            raise ValueError(f"multiple drivers on patch wire {out_b!r}")
        patch_drivers[out_b] = [x for x in in_bs if x not in CONSTANTS]

    for lhs_b, rhs_b in patch_net["assigns"]:
        if lhs_b in patch_in_set:
            raise ValueError(f"assign drives patch input port {lhs_b!r}")
        if lhs_b in patch_drivers:
            raise ValueError(f"multiple drivers on patch wire {lhs_b!r}")
        patch_drivers[lhs_b] = [] if rhs_b in CONSTANTS else [rhs_b]

    defined_in_patch = patch_in_set | set(patch_drivers.keys())
    for drv_b, fanins in patch_drivers.items():
        for fi in fanins:
            if fi not in defined_in_patch:
                raise ValueError(f"undriven wire {fi!r} used in top_eco")

    for out_b in patch_net["output_bits"]:
        if out_b not in patch_drivers:
            raise ValueError(f"patch output port {out_b!r} is undriven in top_eco")

    # Compute exact cost per Section 5.3, Section 6.1, and Q&A A12
    num_wires = len(patch_net["all_wires"])
    prim_cost = sum(len(in_bs) - 2 for _prim, _inst, _out_b, in_bs in patch_net["gates"])
    const_cost = len(patch_net["constants"])
    total_cost = num_wires + prim_cost + const_cost

    # Stitch patch onto G1 bit-level netlist and check global combinational acyclicity
    # Every signal `s` in G1 has:
    #   orig_node(s): driven by G1's original driver of `s` (primary input, gate, or assign)
    #   post_node(s): driven by patch output `s` if `s` in patch_out_set else orig_node(s)
    node_deps = {}  # canonical_node -> list of canonical_nodes it depends on
    g1_pi_set = set(g1_net["input_bits"])

    for pi in g1_net["input_bits"]:
        node_deps[("g1_orig", pi)] = []
    for prim, _inst, out_b, in_bs in g1_net["gates"]:
        node_deps[("g1_orig", out_b)] = [("g1_post", x) for x in in_bs if x not in CONSTANTS]
    for lhs_b, rhs_b in g1_net["assigns"]:
        node_deps[("g1_orig", lhs_b)] = [] if rhs_b in CONSTANTS else [("g1_post", rhs_b)]

    for s in g1_signals:
        if s in patch_out_set:
            node_deps[("g1_post", s)] = [("eco", s)]
        else:
            node_deps[("g1_post", s)] = [("g1_orig", s)]

    for b, (is_pre, g1_bit) in patch_in_map.items():
        node_deps[("eco", b)] = [("g1_orig" if is_pre else "g1_post", g1_bit)]
    for drv_b, fanins in patch_drivers.items():
        node_deps[("eco", drv_b)] = [("eco", fi) for fi in fanins]

    # Kahn topological sort to detect any combinational cycle
    indeg = {u: 0 for u in node_deps}
    rev_adj = {u: [] for u in node_deps}
    for u, deps in node_deps.items():
        for v in deps:
            if v not in node_deps:
                raise ValueError(f"signal {v[1]!r} has no driver in G1.v")
            indeg[u] += 1
            rev_adj[v].append(u)
    q = deque(u for u, d in indeg.items() if d == 0)
    visited = 0
    while q:
        u = q.popleft()
        visited += 1
        for w in rev_adj[u]:
            indeg[w] -= 1
            if indeg[w] == 0:
                q.append(w)
    if visited != len(node_deps):
        raise ValueError("patched netlist contains a combinational logic loop")

    # Emit clean flat Verilog with identical top interface to G1/R2
    wire_id_map = {}

    def wid(key):
        if key in CONSTANTS:
            return key
        if key not in wire_id_map:
            wire_id_map[key] = f"_w{len(wire_id_map)}"
        return wire_id_map[key]

    lines = [f"module top ({', '.join(_fmt_id(p) for p in g1_net['header_ports'])});"]
    for p_nm, _bits in g1_net["input_ports"]:
        if p_nm in g1_net["vectors"]:
            msb, lsb, _ = g1_net["vectors"][p_nm]
            lines.append(f"  input [{msb}:{lsb}] {_fmt_id(p_nm)};")
        else:
            lines.append(f"  input {_fmt_id(p_nm)};")
    for p_nm, _bits in g1_net["output_ports"]:
        if p_nm in g1_net["vectors"]:
            msb, lsb, _ = g1_net["vectors"][p_nm]
            lines.append(f"  output [{msb}:{lsb}] {_fmt_id(p_nm)};")
        else:
            lines.append(f"  output {_fmt_id(p_nm)};")

    body_lines = []
    # Connect primary inputs to ("g1_orig", pi)
    for pi in g1_net["input_bits"]:
        body_lines.append(f"  assign {wid(('g1_orig', pi))} = {_fmt_bit_ref(pi, g1_net['vectors'])};")

    # G1 original gates & assigns: outputs drive ("g1_orig", out), inputs read ("g1_post", in)
    for idx, (prim, _inst, out_b, in_bs) in enumerate(g1_net["gates"]):
        ins = ", ".join(x if x in CONSTANTS else wid(("g1_post", x)) for x in in_bs)
        body_lines.append(f"  {prim} _g1_{idx} ({wid(('g1_orig', out_b))}, {ins});")
    for lhs_b, rhs_b in g1_net["assigns"]:
        rhs_s = rhs_b if rhs_b in CONSTANTS else wid(("g1_post", rhs_b))
        body_lines.append(f"  assign {wid(('g1_orig', lhs_b))} = {rhs_s};")

    # Post-ECO multiplexer (unpatched wires pass through; patched wires come from eco)
    for s in sorted(g1_signals):
        src = ("eco", s) if s in patch_out_set else ("g1_orig", s)
        body_lines.append(f"  assign {wid(('g1_post', s))} = {wid(src)};")

    # Patch inputs
    for b, (is_pre, g1_bit) in patch_in_map.items():
        src = ("g1_orig" if is_pre else "g1_post", g1_bit)
        body_lines.append(f"  assign {wid(('eco', b))} = {wid(src)};")

    # Patch gates & assigns
    for idx, (prim, _inst, out_b, in_bs) in enumerate(patch_net["gates"]):
        ins = ", ".join(x if x in CONSTANTS else wid(("eco", x)) for x in in_bs)
        body_lines.append(f"  {prim} _eco_{idx} ({wid(('eco', out_b))}, {ins});")
    for lhs_b, rhs_b in patch_net["assigns"]:
        rhs_s = rhs_b if rhs_b in CONSTANTS else wid(("eco", rhs_b))
        body_lines.append(f"  assign {wid(('eco', lhs_b))} = {rhs_s};")

    # Drive top primary outputs from ("g1_post", po)
    for po in g1_net["output_bits"]:
        body_lines.append(f"  assign {_fmt_bit_ref(po, g1_net['vectors'])} = {wid(('g1_post', po))};")

    if wire_id_map:
        all_w = list(wire_id_map.values())
        for i in range(0, len(all_w), 16):
            lines.append("  wire " + ", ".join(all_w[i:i + 16]) + ";")
    lines.extend(body_lines)
    lines.append("endmodule\n")

    breakdown = {
        "patch_cost": total_cost,
        "num_wires": num_wires,
        "primitive_cost": prim_cost,
        "num_primitives": len(patch_net["gates"]),
        "num_assigns": len(patch_net["assigns"]),
        "num_constants": const_cost,
        "patched_outputs": len(patch_net["output_bits"]),
        "support_inputs": len(patch_net["input_bits"]),
    }
    return "\n".join(lines), breakdown


def _fmt_id(name):
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$]*", name):
        return name
    return f"\\{name} "


def _fmt_bit_ref(bit_name, vectors):
    m = re.fullmatch(r"(.+)\[(\d+)\]", bit_name)
    if m and m.group(1) in vectors:
        return f"{_fmt_id(m.group(1))}[{m.group(2)}]"
    return _fmt_id(bit_name)


def _normalize_r2_verilog(r2_text):
    """Normalize uppercase gate keywords (`AND`/`OR` in test01) for Yosys."""
    return re.sub(
        r"\b(AND|OR|NAND|NOR|XOR|XNOR|NOT|BUF)\b(?=\s+[A-Za-z_\\])",
        lambda m: m.group(1).lower(),
        r2_text,
    )


def _synth_to_aig(yosys_cmd, env, verilog_path, aig_path, timeout=None):
    script = (
        f"read_verilog {verilog_path.name}; "
        "hierarchy -check -top top; "
        "proc; flatten; opt_clean; check -assert; opt -fast; "
        f"aigmap; opt -fast; write_aiger -zinit {aig_path.name}"
    )
    p = subprocess.run(
        yosys_cmd + ["-q", "-p", script],
        cwd=verilog_path.parent,
        env=env,
        capture_output=True,
        text=True,
        errors="replace",
        timeout=timeout,
    )
    if p.returncode != 0 or not aig_path.is_file():
        log = (p.stdout + p.stderr).strip().splitlines()
        err_ln = next((ln for ln in log if "ERROR" in ln), log[-1] if log else "yosys failed")
        return False, err_ln.strip()
    return True, "ok"


def _run_cec(abc_cmd, env, gold_aig, gate_aig, timeout=None):
    p = subprocess.run(
        abc_cmd + ["-c", f"cec {gold_aig.name} {gate_aig.name}"],
        cwd=gold_aig.parent,
        env=env,
        capture_output=True,
        text=True,
        errors="replace",
        timeout=timeout,
    )
    lines = (p.stdout + p.stderr).strip().splitlines()
    if p.returncode == 0:
        for ln in lines:
            if re.match(r"^Networks are equivalent[. ]", ln):
                return True, "equivalent"
            if ln.startswith("Networks are NOT EQUIVALENT."):
                return False, ln.strip()
    return None, (lines[-1] if lines else f"ABC produced no verdict (rc={p.returncode})")


def score(case, out_dir, spec=None):
    # 1. Verify trusted inputs and formal tools BEFORE reading untrusted output
    r1_path, r2_path, g1_path = _resolve_case_files(case)
    for label, p in (("r1.v", r1_path), ("r2.v", r2_path), ("g1.v", g1_path)):
        if not os.path.isfile(p) or not os.access(p, os.R_OK):
            return _err("JUDGE_ERROR", f"missing or unreadable trusted input {label}: {p}")

    yosys_cmd, abc_cmd, env = _find_yosys_abc()
    if not yosys_cmd or not abc_cmd:
        return _err("JUDGE_ERROR", "yosys / yosys-abc formal tools unavailable")

    try:
        with open(g1_path, encoding="utf-8", errors="replace") as f:
            g1_text = f.read()
        with open(r2_path, encoding="utf-8", errors="replace") as f:
            r2_text = f.read()
        g1_net = _parse_netlist(g1_text, expected_module="top", strict_patch=False)
    except Exception as exc:
        return _err("JUDGE_ERROR", f"failed to parse trusted G1.v: {exc}")

    # 2. Validate untrusted output shape
    entry = ((spec or {}).get("run") or {}).get("entry_output", "patch.v")
    patch_path = os.path.join(out_dir, entry)
    try:
        st = os.lstat(patch_path)
    except FileNotFoundError:
        return _err("NO_OUTPUT", f"missing {entry}")
    except OSError as exc:
        return _err("INVALID", f"cannot stat {entry}: {exc}")

    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        return _err("INVALID", f"{entry} must be a regular file (not symlink/FIFO/directory)")
    if st.st_size == 0:
        return _err("INVALID", f"{entry} is empty")

    try:
        with open(patch_path, encoding="utf-8") as f:
            patch_text = f.read()
    except (OSError, UnicodeDecodeError) as exc:
        return _err("INVALID", f"cannot read {entry} as UTF-8 Verilog: {exc}")

    # 3. Parse patch.v, enforce structural/semantic rules, compute cost, stitch onto G1
    try:
        patch_net = _parse_netlist(patch_text, expected_module="top_eco", strict_patch=True)
        patched_verilog, breakdown = _validate_and_apply_patch(g1_net, patch_net)
    except ValueError as exc:
        return _err("INVALID", f"invalid ECO patch: {exc}")

    # 4. Run Yosys + ABC combinational equivalence checking against R2.v
    with tempfile.TemporaryDirectory(prefix="iccad21a_") as td:
        tmp = Path(td)
        gold_v = tmp / "gold.v"
        gate_v = tmp / "gate.v"
        gold_aig = tmp / "gold.aig"
        gate_aig = tmp / "gate.aig"
        gold_v.write_text(_normalize_r2_verilog(r2_text), encoding="utf-8")
        gate_v.write_text(patched_verilog, encoding="utf-8")

        gold_ok, gold_msg = _synth_to_aig(yosys_cmd, env, gold_v, gold_aig)
        if not gold_ok:
            return _err("JUDGE_ERROR", f"gold R2.v synthesis failed: {gold_msg}")

        gate_ok, gate_msg = _synth_to_aig(yosys_cmd, env, gate_v, gate_aig)
        if not gate_ok:
            ref_v = tmp / "ref.v"
            ref_v.write_text("module top(a, o); input a; output o; buf g(o, a); endmodule\n", encoding="utf-8")
            ctrl_ok, _ = _synth_to_aig(yosys_cmd, env, ref_v, tmp / "ref.aig", timeout=CONTROL_TIMEOUT_S)
            return _err("INVALID" if ctrl_ok else "JUDGE_ERROR", f"patched netlist synthesis failed: {gate_msg}")

        eq, cec_msg = _run_cec(abc_cmd, env, gold_aig, gate_aig)
        if eq is None:
            ctrl_eq, _ = _run_cec(abc_cmd, env, gold_aig, gold_aig, timeout=CONTROL_TIMEOUT_S)
            return _err("INVALID" if ctrl_eq is True else "JUDGE_ERROR", f"CEC inconclusive: {cec_msg}")
        if not eq:
            return _err("INVALID", f"patched G1 is not functionally equivalent to R2: {cec_msg}")

    return {
        "status": "VALID",
        "objective": breakdown["patch_cost"],
        "legal": True,
        "spec_constraint_valid": True,
        "detail": breakdown,
    }
