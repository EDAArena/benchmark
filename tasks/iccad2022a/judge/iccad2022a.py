"""Adapter and formal RTL cost/equivalence judge for ICCAD 2022 Problem A.

Problem A: Learning Arithmetic Operations from Gate-Level Circuit (Cadence).
Given a flattened gate-level primitive netlist `top_primitive.v` (`module top`),
a submission outputs an equivalent synthesizable combinational Verilog RTL file
(`module top` plus optional submodules) using only the operators and keywords
permitted in Appendix A, Appendix B, and official Q&A A1–A15.

Checked against the published costs and rounded reduction rates in
`2022CAD_Beta Test results_Problem A.pdf`:
  1. `module_cost` sums Appendix A operator costs (including bit-width-weighted
     bitwise `~ & | ^ ~^`, per-symbol `{}`/`{{}}` concatenation/replication,
     `[]`/`[:]` bit/part-selects, arithmetic/relational/logical/reduction/shift/
     ternary operators), Appendix B keyword costs (`if` = 1, non-default `case`
     items = 2 each, primitive gate instantiations = 1 each), and submodule
     instantiation costs (`module_cost(sub)` per instance).
  2. The baseline denominator in `reduction_rate = (1 - cost / baseline_cost)`
     is `module_cost(top_primitive.v)` (= primitive gate count + bit-select
     count in `top_primitive.v`), so an unreduced copy of `top_primitive.v`
     yields `reduction_rate = 0.0%` on every case.
  3. Hard contest scoring gates (Section 4):
       * Functional 2-value combinational equivalence to `top_primitive.v`
         (Yosys synthesis, latch/FF prohibition, pin alignment, ABC `cec`).
       * `reduction_rate >= 70%` (`10 * cost <= 3 * baseline_cost`).
"""

from collections import Counter
from io import BytesIO
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile

ROOT = "/opt/eda-benchmark/evidence"
BASE = os.path.join(ROOT, "work/bench/iccad2022a")

CONTROL_TIMEOUT_S = 30

ALLOWED_PRIMS = frozenset({"and", "nand", "or", "nor", "xor", "xnor", "not", "buf"})

# Appendix B allowed Verilog keywords; sequential/unsynthesizable constructs are forbidden
FORBIDDEN_KEYWORDS = frozenset({
    "posedge", "negedge", "initial", "function", "endfunction", "task", "endtask",
    "generate", "endgenerate", "genvar", "while", "repeat", "forever", "fork", "join",
    "specify", "endspecify", "primitive", "endprimitive", "table", "endtable",
    "tri", "tri0", "tri1", "wand", "wor", "supply0", "supply1", "real", "realtime",
    "time", "inout", "defparam", "localparam", "wait", "disable", "force", "release",
    "deassign", "event",
})
ALLOWED_SYSFUNCS = frozenset({"$signed", "$unsigned"})

_COMMENT_OR_ESC_RE = re.compile(
    r"(?P<COMMENT>//[^\n]*|/\*.*?\*/)"
    r"|(?P<ESC>\\\S+)"
    r"|(?P<DIRECTIVE>\x60|\(\*(?!\s*\)))"
    r"|(?P<SYS>\$[A-Za-z_][A-Za-z_0-9$]*)"
    r"|(?P<HASH>#)"
    r"|(?P<ID>\b[A-Za-z_][A-Za-z_0-9$]*\b)",
    re.DOTALL,
)

_AST_LINE_RE = re.compile(
    r"^(?P<indent>\s*)(?P<kind>AST_[A-Z0-9_]+)\s+<(?P<loc>[^>]+)>\s+\[(?P<ptr>[^\]]+)\](?P<rest>.*)$"
)
_STR_ATTR_RE = re.compile(r"\bstr='([^']*)'")
_RANGE_ATTR_RE = re.compile(r"\b(?:swapped_)?range=\[(-?\d+):(-?\d+)\]")
_PORT_ATTR_RE = re.compile(r"\bport=(\d+)")
_BITS_ATTR_RE = re.compile(r"\bbits='[^']*'\((\d+)\)")
_INT_ATTR_RE = re.compile(r"\bint=(-?\d+)")


class _AstNode:
    __slots__ = ("kind", "loc", "attrs", "name", "rng", "port_id", "bits_w", "int_val", "children")

    def __init__(self, kind, loc, rest):
        self.kind = kind
        self.loc = loc
        self.attrs = rest
        m_str = _STR_ATTR_RE.search(rest)
        raw_name = m_str.group(1) if m_str else ""
        self.name = raw_name[1:] if raw_name.startswith("\\") else raw_name
        m_rng = _RANGE_ATTR_RE.search(rest)
        self.rng = (int(m_rng.group(1)), int(m_rng.group(2))) if m_rng else None
        if self.rng and "swapped_range=" in rest:
            self.rng = self.rng[::-1]
        m_port = _PORT_ATTR_RE.search(rest)
        self.port_id = int(m_port.group(1)) if m_port else None
        m_bits = _BITS_ATTR_RE.search(rest)
        self.bits_w = int(m_bits.group(1)) if m_bits else None
        m_int = _INT_ATTR_RE.search(rest)
        self.int_val = int(m_int.group(1)) if m_int else (0 if self.bits_w is not None else None)
        self.children = []


def _err(status, detail, objective=None):
    return {
        "status": status,
        "objective": objective,
        "legal": False if status == "INVALID" else None,
        "spec_constraint_valid": False if status == "INVALID" else None,
        "detail": detail,
    }


def _find_yosys_abc():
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

    return None, None, env


def _resolve_gold_path(case):
    cid = case["id"]
    inp = case.get("input") or os.path.join(BASE, f"{cid}.v")
    if not os.path.isabs(inp) and not os.path.isfile(inp):
        inp = os.path.join(BASE, f"{cid}.v")
    return inp


def _compute_primitive_baseline_cost(gold_text):
    """Compute exact module_cost(top_primitive.v) = #primitives + #bit_selects."""
    no_comment = re.sub(r"//[^\n]*|/\*.*?\*/", " ", gold_text, flags=re.DOTALL)
    gate_lines = [
        ln for ln in no_comment.splitlines()
        if not ln.strip().startswith(("module", "input", "output", "wire", "endmodule"))
    ]
    gtxt = "\n".join(gate_lines)
    n_prims = len(re.findall(r"\b(?:and|or|nand|nor|xor|xnor|not|buf)\b", gtxt))
    n_bitsel = len(re.findall(r"\[", gtxt))
    return n_prims + n_bitsel, n_prims


def _check_lexical_whitelist(rtl_text):
    previous = ""
    for m in _COMMENT_OR_ESC_RE.finditer(rtl_text):
        kind = m.lastgroup
        tok = m.group()
        if kind == "DIRECTIVE" or (kind == "COMMENT" and re.search(
                r"\b(?:synopsys|synthesis)\s+(?:translate_off|translate_on|parallel_case|full_case)\b", tok)):
            raise ValueError("preprocessor directives and synthesis attributes are outside Appendix B")
        if kind == "COMMENT":
            continue
        if kind == "HASH" and (previous in ALLOWED_PRIMS or previous in {"assign", "wire", "reg", "always", "begin"}
                               or re.match(r"\s*\d", rtl_text[m.end():])):
            raise ValueError("delay controls are not allowed")
        previous = tok
        if kind == "SYS":
            if tok not in ALLOWED_SYSFUNCS:
                raise ValueError(f"system function/task {tok!r} is not allowed (only $signed/$unsigned)")
        elif kind == "ID":
            if tok in FORBIDDEN_KEYWORDS:
                raise ValueError(f"keyword {tok!r} is not in Appendix B allowed keywords")


def _parse_yosys_ast_dump(stdout_text, marker):
    modules = []
    search_from = 0
    while True:
        idx = stdout_text.find(marker, search_from)
        if idx == -1:
            break
        end_idx = stdout_text.find("--- END OF AST DUMP ---", idx)
        if end_idx == -1:
            end_idx = len(stdout_text)
        section = stdout_text[idx:end_idx]
        search_from = end_idx + len("--- END OF AST DUMP ---")

        roots = []
        stack = []  # list of (indent_len, _AstNode)
        attribute_indent = None
        for ln in section.splitlines()[1:]:
            if ln.lstrip().startswith("ATTR "):
                # Yosys emits metadata such as dynports for parameterized modules.
                attribute_indent = len(ln) - len(ln.lstrip())
                continue
            m = _AST_LINE_RE.match(ln)
            if not m:
                continue
            ind = len(m.group("indent"))
            if attribute_indent is not None and ind > attribute_indent:
                continue
            attribute_indent = None
            node = _AstNode(m.group("kind"), m.group("loc"), m.group("rest"))
            while stack and stack[-1][0] >= ind:
                stack.pop()
            if stack:
                stack[-1][1].children.append(node)
            else:
                roots.append(node)
            stack.append((ind, node))
        modules.extend(r for r in roots if r.kind == "AST_MODULE")
    if not modules:
        raise ValueError(f"missing AST dump marker {marker!r}")
    return modules


def _read_asts(yosys_cmd, env, verilog_path):
    p = subprocess.run(
        yosys_cmd + ["-p", f"read_verilog -noopt -dump_ast1 -dump_ast2 {verilog_path.name}"],
        cwd=verilog_path.parent,
        env=env,
        capture_output=True,
        text=True,
        errors="replace",
    )
    out = p.stdout + p.stderr
    if p.returncode != 0:
        err_ln = next((ln for ln in out.splitlines() if "ERROR:" in ln), "Verilog parse error")
        raise ValueError(err_ln.strip())
    ast1 = _parse_yosys_ast_dump(out, "Dumping AST before simplification:")
    ast2 = _parse_yosys_ast_dump(out, "Dumping AST after simplification:")
    return ast1, ast2


def _parameter_values(module, overrides):
    params = [child.name for child in module.children if child.kind == "AST_PARAMETER"]
    values = {}
    for i, param in enumerate(overrides):
        if i >= len(params) or len(param.children) != 1:
            raise ValueError(f"invalid parameter override on {module.name}")
        name = param.name or params[i]
        value = param.children[0]
        bits = re.search(r"\bbits='([01]+)'", value.attrs)
        if name not in params or name in values or value.kind != "AST_CONSTANT" or not bits:
            raise ValueError(f"invalid constant parameter {name!r} on {module.name}")
        signed = "s" if " signed" in value.attrs else ""
        values[name] = f"{len(bits[1])}'{signed}b{bits[1]}"
    return tuple(sorted(values.items()))


def _with_parameters(source, module, values):
    """Apply literal overrides in a private copy used only to measure this instance.

    Yosys's AST dump precedes hierarchy parameter derivation. Reuse its parser for
    actual widths and loop bounds. The equivalence proof always reads the original.
    """
    lines = source.splitlines(keepends=True)
    delimiters = re.compile(rb"//[^\n]*|/\*.*?\*/|\\\S+|[(){}\[\],;=]", re.DOTALL)
    edits = []
    for param in module.children:
        if param.kind != "AST_PARAMETER" or param.name not in values:
            continue
        span = _parse_loc_span(param.loc)
        if not span:
            raise ValueError("missing parameter declaration location")
        line, column = span[1]
        offset = sum(map(len, lines[:line - 1])) + column - 1
        depth = 0
        start = None
        for match in delimiters.finditer(source, offset):
            token = match.group()
            if len(token) != 1:
                continue
            if token == b"=" and start is None:
                start = match.end()
            elif depth == 0 and token in (b",", b")", b";"):
                if start is None:
                    raise ValueError("missing parameter initializer")
                edits.append((start, match.start(), values[param.name].encode()))
                break
            elif token in b"({[":
                depth += 1
            elif token in b")}]":
                depth -= 1
    if len(edits) != len(values):
        raise ValueError("unresolved module parameters")
    for start, end, value in sorted(edits, reverse=True):
        source = source[:start] + value + source[end:]
    return source


def _dump_asts(yosys_cmd, env, verilog_path):
    before, after = _read_asts(yosys_cmd, env, verilog_path)
    original = {module.name: module for module in before}
    variants = {}
    pending = [(module, {"top"}) for module in after if module.name == "top"]
    modules = {module.name: module for module in after}
    visited = set()
    while pending:
        module, ancestors = pending.pop()
        if module.name in visited:
            continue
        visited.add(module.name)
        for cell in module.children:
            if cell.kind != "AST_CELL":
                continue
            ref = next((node for node in cell.children if node.kind == "AST_CELLTYPE"), None)
            if ref is None or ref.name not in original:
                raise ValueError("undefined submodule")
            if ref.name in ancestors:
                raise ValueError(f"recursive module instantiation involving {ref.name!r}")
            path = ancestors | {ref.name}
            params = [node for node in cell.children if node.kind == "AST_PARASET"]
            if not params:
                pending.append((modules[ref.name], path))
                continue
            source = original[ref.name]
            values = _parameter_values(source, params)
            key = (ref.name, values)
            if key not in variants:
                copy = verilog_path.with_name("specialized.v")
                copy.write_bytes(_with_parameters(verilog_path.read_bytes(), source, dict(values)))
                raw, expanded = _read_asts(yosys_cmd, env, copy)
                body = next(node for node in raw if node.name == ref.name)
                actual = next(node for node in expanded if node.name == ref.name)
                body.name = actual.name = key
                before.append(body)
                after.append(actual)
                variants[key] = actual
                pending.append((actual, path))
            ref.name = key
    return before, after


def _extract_ports_from_gold(gold_text):
    """Extract ordered primary ports [(name, dir, rng_or_None)] from top_primitive.v."""
    no_comment = re.sub(r"//[^\n]*|/\*.*?\*/", " ", gold_text, flags=re.DOTALL)
    m_hdr = re.search(r"\bmodule\s+top\s*\(([^)]*)\)\s*;", no_comment)
    if not m_hdr:
        raise ValueError("cannot parse module top header in gold netlist")
    port_order = [p.strip() for p in m_hdr.group(1).split(",") if p.strip()]
    dirs = {}
    ranges = {}
    for stmt in no_comment[m_hdr.end():].split(";"):
        s = stmt.strip()
        m_decl = re.match(r"^(input|output)\s*(?:\[\s*(\d+)\s*:\s*(\d+)\s*\])?\s*(.+)$", s, re.DOTALL)
        if m_decl:
            d, msb, lsb, names_str = m_decl.groups()
            rng = (int(msb), int(lsb)) if msb is not None else None
            for nm in names_str.split(","):
                nm = nm.strip()
                if nm:
                    dirs[nm] = d
                    ranges[nm] = rng
    return [(p, dirs[p], ranges[p]) for p in port_order]


def _extract_ports_from_ast2_top(top_mod):
    ports = []
    for ch in top_mod.children:
        if ch.kind == "AST_WIRE" and ch.port_id is not None:
            if " signed" in ch.attrs:
                raise ValueError(f"port {ch.name!r} changes the unsigned declaration")
            is_in = " input" in ch.attrs
            is_out = " output" in ch.attrs
            if is_in and is_out:
                raise ValueError(f"inout port {ch.name!r} is not allowed")
            direction = "input" if is_in else ("output" if is_out else None)
            # Distinguish explicit 1-bit vector [0:0] vs scalar by AST_RANGE child loc
            rng = None
            if ch.rng is not None:
                rng_ch = next((c for c in ch.children if c.kind == "AST_RANGE"), None)
                if rng_ch is not None:
                    rng = ch.rng
                elif ch.rng != (0, 0):
                    rng = ch.rng
            ports.append((ch.port_id, ch.name, direction, rng))
    ports.sort(key=lambda x: x[0])
    return [(nm, d, rng) for (_pid, nm, d, rng) in ports]


def _parse_loc_span(loc):
    m = re.search(r":(\d+)\.(\d+)-(\d+)\.(\d+)$", loc)
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2))), (int(m.group(3)), int(m.group(4)))


def _span_in_any(loc, parent_ranges):
    sp = _parse_loc_span(loc)
    if sp is None:
        return False
    s0, s1 = sp
    if s0 == (0, 0) and s1 == (0, 0):
        return False
    return any(p0 <= s0 and s1 <= p1 for (p0, p1) in parent_ranges)


def _collect_ast1_info(ast1_modules):
    """Retain primitive arguments and loop control locations before lowering."""
    info = {}
    for mod in ast1_modules:
        primitives = []
        steps = set()

        def walk(node):
            if node.kind == "AST_CONSTANT" and re.search(r"bits='[^']*[xz?]", node.attrs):
                raise ValueError("data constants must be two-valued")
            if node.kind == "AST_PRIMITIVE":
                if node.name.lower() not in ALLOWED_PRIMS:
                    raise ValueError(f"unsupported primitive {node.name!r}")
                primitives.append(node)
            if node.kind == "AST_FOR":
                steps.add(node.children[2].loc)
            # Pattern masks in casex/casez are part of the comparison syntax.
            children = node.children[-1:] if node.kind in ("AST_CONDX", "AST_CONDZ") else node.children
            for ch in children:
                walk(ch)

        walk(mod)
        info[mod.name] = (primitives, steps)
    return info


def _indexed_select(node):
    """Recover the single base expression copied into both bounds by Yosys."""
    if len(node.children) != 2:
        return None
    high, low = node.children
    if high.kind == "AST_SUB" and low.kind == "AST_ADD":
        offset, width = low, high.children[0].children[-1]
    elif high.kind == "AST_ADD" and low.kind == "AST_SUB":
        offset, width = high, low.children[-1]
    else:
        return None
    if offset.children[0].kind != "AST_SELFSZ" or width.kind != "AST_CONSTANT":
        return None
    return offset.children[0].children[0], width.int_val


def _constant_expression(expr):
    if expr.kind == "AST_CONSTANT":
        return True
    return (expr.kind != "AST_IDENTIFIER" and bool(expr.children)
            and all(_constant_expression(child) for child in expr.children))


def _compute_rtl_cost(ast1_modules, ast2_modules):
    """Compute exact Appendix A & B cost of `top` (with submodules, widths, for-unrolling)."""
    ast1_info = _collect_ast1_info(ast1_modules)
    mod_map = {m.name: m for m in ast2_modules}
    if "top" not in mod_map:
        raise ValueError("output RTL must define module 'top'")

    memo_cost = {}
    visiting = set()

    def module_port_widths(mod):
        pw_by_idx = {}
        pw_by_name = {}
        for ch in mod.children:
            if ch.kind == "AST_WIRE" and ch.port_id is not None:
                w = abs(ch.rng[0] - ch.rng[1]) + 1 if ch.rng is not None else 1
                pw_by_idx[ch.port_id - 1] = w
                pw_by_name[ch.name] = w
        return pw_by_idx, pw_by_name

    def get_module_cost(mod_name):
        if mod_name in memo_cost:
            return memo_cost[mod_name]
        if mod_name in visiting:
            raise ValueError(f"recursive module instantiation involving {mod_name!r}")
        if mod_name not in mod_map:
            raise ValueError(f"instantiated module {mod_name!r} is undefined")
        visiting.add(mod_name)
        mod = mod_map[mod_name]
        primitives, for_step_locs = ast1_info[mod_name]
        prim_spans = {node.loc for node in primitives}
        prim_ranges = [sp for loc in prim_spans if (sp := _parse_loc_span(loc)) is not None]

        sym_widths = {}
        for ch in mod.children:
            if ch.kind in ("AST_WIRE", "AST_PARAMETER", "AST_LOCALPARAM", "AST_MEMORY"):
                w = abs(ch.rng[0] - ch.rng[1]) + 1 if ch.rng is not None else 1
                sym_widths[ch.name] = w

        def self_width(expr):
            k = expr.kind
            if k == "AST_CONSTANT":
                return expr.bits_w or 32
            if k == "AST_IDENTIFIER":
                rng_ch = next((c for c in expr.children if c.kind == "AST_RANGE"), None)
                if rng_ch is not None:
                    if rng_ch.rng is not None:
                        return abs(rng_ch.rng[0] - rng_ch.rng[1]) + 1
                    indexed = _indexed_select(rng_ch)
                    if indexed:
                        return indexed[1]
                    if len(rng_ch.children) == 2 and all(c.int_val is not None for c in rng_ch.children):
                        return abs(rng_ch.children[0].int_val - rng_ch.children[1].int_val) + 1
                    return 1
                return sym_widths.get(expr.name, 1)
            if k == "AST_CONCAT":
                return sum(self_width(c) for c in expr.children)
            if k == "AST_REPLICATE":
                rep = expr.children[0].int_val if expr.children else 1
                if rep is None or rep < 0:
                    raise ValueError("replication count must be a non-negative constant")
                return max(1, rep) * self_width(expr.children[1])
            if k in (
                "AST_LOGIC_NOT", "AST_LOGIC_AND", "AST_LOGIC_OR",
                "AST_EQ", "AST_NE", "AST_EQX", "AST_NEX",
                "AST_LT", "AST_LE", "AST_GT", "AST_GE",
                "AST_REDUCE_AND", "AST_REDUCE_OR", "AST_REDUCE_XOR", "AST_REDUCE_XNOR", "AST_REDUCE_BOOL",
            ):
                return 1
            if k in (
                "AST_SHIFT_LEFT", "AST_SHIFT_RIGHT", "AST_SHIFT_SLEFT", "AST_SHIFT_SRIGHT",
                "AST_POW", "AST_POS", "AST_NEG", "AST_BIT_NOT", "AST_TO_SIGNED", "AST_TO_UNSIGNED",
            ):
                return self_width(expr.children[0])
            if k in (
                "AST_ADD", "AST_SUB", "AST_MUL", "AST_DIV", "AST_MOD",
                "AST_BIT_AND", "AST_BIT_OR", "AST_BIT_XOR", "AST_BIT_XNOR",
            ):
                return max(self_width(expr.children[0]), self_width(expr.children[1]))
            if k == "AST_TERNARY":
                return max(self_width(expr.children[1]), self_width(expr.children[2]))
            raise ValueError(f"unsupported expression construct {k}")

        breakdown = {
            "arith_ops": 0,
            "bitwise_bits": 0,
            "concat_symbols": 0,
            "bit_selects": 0,
            "rel_eq_logic_ops": 0,
            "reduction_ops": 0,
            "shift_ops": 0,
            "ternary_ops": 0,
            "if_keywords": 0,
            "case_item_cost": 0,
            "primitive_gates": len(primitives),
            "submodule_cost": 0,
        }

        def eval_expr(expr, ctx_w):
            k = expr.kind
            if k == "AST_CONSTANT":
                return 0
            if k == "AST_IDENTIFIER":
                c_tot = 0
                for ch in expr.children:
                    if ch.kind == "AST_RANGE":
                        breakdown["bit_selects"] += 1
                        c_tot += 1
                        indexed = _indexed_select(ch)
                        for idx_expr in ([indexed[0]] if indexed else ch.children):
                            c_tot += eval_expr(idx_expr, self_width(idx_expr))
                    else:
                        raise ValueError(f"unsupported identifier modifier {ch.kind}")
                return c_tot
            if k == "AST_CONCAT":
                nsym = len(expr.children)
                breakdown["concat_symbols"] += nsym
                return nsym + sum(eval_expr(ch, self_width(ch)) for ch in expr.children)
            if k == "AST_REPLICATE":
                rep_node, body_node = expr.children[0], expr.children[1]
                if rep_node.kind != "AST_CONSTANT" or rep_node.int_val is None or rep_node.int_val <= 0:
                    raise ValueError("replication count must be a positive constant")
                rep = rep_node.int_val
                elems = body_node.children if body_node.kind == "AST_CONCAT" else [body_node]
                nsym = rep * len(elems)
                breakdown["concat_symbols"] += nsym
                return nsym + sum(eval_expr(el, self_width(el)) for el in elems)
            if k == "AST_BIT_NOT":
                w = max(ctx_w, self_width(expr))
                breakdown["bitwise_bits"] += w
                return w + eval_expr(expr.children[0], w)
            if k in ("AST_BIT_AND", "AST_BIT_OR", "AST_BIT_XOR", "AST_BIT_XNOR"):
                w = max(ctx_w, self_width(expr))
                breakdown["bitwise_bits"] += w
                return w + eval_expr(expr.children[0], w) + eval_expr(expr.children[1], w)
            if k in ("AST_ADD", "AST_SUB", "AST_MUL", "AST_DIV", "AST_MOD"):
                w = max(ctx_w, self_width(expr))
                breakdown["arith_ops"] += 1
                return 1 + eval_expr(expr.children[0], w) + eval_expr(expr.children[1], w)
            if k in ("AST_POS", "AST_NEG"):
                w = max(ctx_w, self_width(expr))
                breakdown["arith_ops"] += 1
                return 1 + eval_expr(expr.children[0], w)
            if k == "AST_POW":
                if len(expr.children) < 2 or not _constant_expression(expr.children[1]):
                    raise ValueError("exponentiation '**' requires a constant exponent (Q&A A13/A14)")
                w = max(ctx_w, self_width(expr))
                breakdown["arith_ops"] += 1
                exponent = expr.children[1]
                return 1 + eval_expr(expr.children[0], w) + eval_expr(exponent, self_width(exponent))
            if k in ("AST_SHIFT_LEFT", "AST_SHIFT_RIGHT", "AST_SHIFT_SLEFT", "AST_SHIFT_SRIGHT"):
                w = max(ctx_w, self_width(expr))
                breakdown["shift_ops"] += 1
                return 1 + eval_expr(expr.children[0], w) + eval_expr(expr.children[1], self_width(expr.children[1]))
            if k in ("AST_LT", "AST_LE", "AST_GT", "AST_GE", "AST_EQ", "AST_NE", "AST_EQX", "AST_NEX"):
                op_w = max(self_width(expr.children[0]), self_width(expr.children[1]))
                breakdown["rel_eq_logic_ops"] += 1
                return 1 + eval_expr(expr.children[0], op_w) + eval_expr(expr.children[1], op_w)
            if k in ("AST_LOGIC_AND", "AST_LOGIC_OR"):
                breakdown["rel_eq_logic_ops"] += 1
                return (
                    1
                    + eval_expr(expr.children[0], self_width(expr.children[0]))
                    + eval_expr(expr.children[1], self_width(expr.children[1]))
                )
            if k == "AST_LOGIC_NOT":
                ch0 = expr.children[0]
                if ch0.kind in ("AST_REDUCE_AND", "AST_REDUCE_OR") and (
                    expr.loc.endswith(":0.0-0.0") or expr.loc == ch0.loc
                ):
                    # Unary reduction nand (~&x) or reduction nor (~|x)
                    inner = ch0.children[0]
                    breakdown["reduction_ops"] += 1
                    return 1 + eval_expr(inner, self_width(inner))
                breakdown["rel_eq_logic_ops"] += 1
                return 1 + eval_expr(ch0, self_width(ch0))
            if k in ("AST_REDUCE_AND", "AST_REDUCE_OR", "AST_REDUCE_XOR", "AST_REDUCE_XNOR", "AST_REDUCE_BOOL"):
                ch0 = expr.children[0]
                breakdown["reduction_ops"] += 1
                return 1 + eval_expr(ch0, self_width(ch0))
            if k == "AST_TERNARY":
                w = max(ctx_w, self_width(expr))
                breakdown["ternary_ops"] += 1
                return (
                    1
                    + eval_expr(expr.children[0], self_width(expr.children[0]))
                    + eval_expr(expr.children[1], w)
                    + eval_expr(expr.children[2], w)
                )
            if k in ("AST_TO_SIGNED", "AST_TO_UNSIGNED"):
                w = max(ctx_w, self_width(expr))
                return eval_expr(expr.children[0], w)
            raise ValueError(f"unsupported expression AST node {k}")

        def eval_stmt(stmt):
            if stmt.loc in prim_spans or (stmt.kind == "AST_ASSIGN" and _span_in_any(stmt.loc, prim_ranges)):
                return 0  # accounted via prim_spans
            if stmt.kind == "AST_ASSIGN" and stmt.loc.endswith(":0.0-0.0") and prim_spans:
                return 0  # synthetic AST_ASSIGN emitted by Yosys when lowering not/buf primitives
            k = stmt.kind
            if k in ("AST_WIRE", "AST_PARAMETER", "AST_LOCALPARAM", "AST_MEMORY", "AST_FOR", "AST_POS_EDGE"):
                if k == "AST_POS_EDGE":
                    raise ValueError("edge-triggered sequential logic is not allowed")
                return 0
            if k in ("AST_BLOCK", "AST_GENBLOCK"):
                return sum(eval_stmt(ch) for ch in stmt.children)
            if k == "AST_ALWAYS":
                total = 0
                for ch in stmt.children:
                    if ch.kind in ("AST_POSEDGE", "AST_NEGEDGE"):
                        raise ValueError("edge-triggered always block is not allowed (combinational only)")
                    if ch.kind == "AST_EDGE":
                        continue
                    total += eval_stmt(ch)
                return total
            if k in ("AST_ASSIGN", "AST_ASSIGN_EQ", "AST_ASSIGN_LE"):
                if k == "AST_ASSIGN" and stmt.loc in prim_spans:
                    return 0  # accounted via prim_spans
                lhs, rhs = stmt.children[0], stmt.children[1]
                if stmt.loc in for_step_locs:
                    return 0
                ctx = max(self_width(lhs), self_width(rhs))
                return eval_expr(lhs, self_width(lhs)) + eval_expr(rhs, ctx)
            if k == "AST_CASE":
                sel = stmt.children[0]
                branches = stmt.children[1:]
                # Distinguish `if (...)` from `case (...)`
                if sel.kind == "AST_REDUCE_BOOL" and sel.loc.endswith(":0.0-0.0"):
                    breakdown["if_keywords"] += 1
                    c_tot = 1 + eval_expr(sel.children[0], self_width(sel.children[0]))
                    for br in branches:
                        for bch in br.children:
                            if bch.kind == "AST_BLOCK":
                                c_tot += eval_stmt(bch)
                    return c_tot
                # `case` / `casex` / `casez`: 2 per non-default item
                label_nodes = [
                    bch
                    for br in branches
                    for bch in br.children[:-1]
                    if bch.kind != "AST_DEFAULT"
                ]
                sel_ctx = max([self_width(sel)] + [self_width(ln) for ln in label_nodes])
                c_tot = eval_expr(sel, sel_ctx)
                for br in branches:
                    if br.kind not in ("AST_COND", "AST_CONDX", "AST_CONDZ"):
                        raise ValueError(f"unexpected case child {br.kind}")
                    body = br.children[-1]
                    for lbl in br.children[:-1]:
                        if lbl.kind == "AST_DEFAULT":
                            continue
                        breakdown["case_item_cost"] += 2
                        c_tot += 2 + eval_expr(lbl, sel_ctx)
                    c_tot += eval_stmt(body)
                return c_tot
            if k == "AST_CELL":
                ctype_node = next((c for c in stmt.children if c.kind == "AST_CELLTYPE"), None)
                if ctype_node is None:
                    raise ValueError("cell missing AST_CELLTYPE")
                sub_name = ctype_node.name
                sub_cost, _ = get_module_cost(sub_name)
                breakdown["submodule_cost"] += sub_cost
                pw_idx, pw_name = module_port_widths(mod_map[sub_name])
                c_tot = sub_cost
                arg_i = 0
                for ch in stmt.children:
                    if ch.kind == "AST_ARGUMENT":
                        if ch.children:
                            arg_expr = ch.children[0]
                            p_w = pw_name.get(ch.name) if ch.name else pw_idx.get(arg_i, 1)
                            c_tot += eval_expr(arg_expr, max(p_w or 1, self_width(arg_expr)))
                        arg_i += 1
                return c_tot
            raise ValueError(f"unsupported module statement {k}")

        prim_total = len(primitives)
        for gate in primitives:
            for argument in gate.children:
                for expr in argument.children:
                    prim_total += eval_expr(expr, self_width(expr))
        mod_cost = prim_total + sum(eval_stmt(ch) for ch in mod.children)
        visiting.remove(mod_name)
        memo_cost[mod_name] = (mod_cost, breakdown)
        return mod_cost, breakdown

    return get_module_cost("top")


# Yosys's standard techmap explicitly opts out of $pow. Expand the constant
# exponent of Q&A A13–14 by repeated squaring, modulo the Verilog result width.
_POWER_MAP = """
(* techmap_celltype = "$pow" *)
module constant_power(A, B, Y);
    parameter A_SIGNED = 0, B_SIGNED = 0;
    parameter A_WIDTH = 1, B_WIDTH = 1, Y_WIDTH = 1;
    parameter [B_WIDTH-1:0] _TECHMAP_CONSTMSK_B_ = 0;
    parameter [B_WIDTH-1:0] _TECHMAP_CONSTVAL_B_ = 0;
    input [A_WIDTH-1:0] A;
    input [B_WIDTH-1:0] B;
    output [Y_WIDTH-1:0] Y;

    wire _TECHMAP_FAIL_ = !(&_TECHMAP_CONSTMSK_B_);
    wire [Y_WIDTH-1:0] base [0:B_WIDTH];
    wire [Y_WIDTH-1:0] product [0:B_WIDTH];
    if (A_SIGNED) assign base[0] = $signed(A);
    else assign base[0] = A;
    assign product[0] = 1;
    genvar i;
    for (i = 0; i < B_WIDTH; i = i + 1) begin
        assign base[i+1] = base[i] * base[i];
        if (_TECHMAP_CONSTVAL_B_[i]) assign product[i+1] = product[i] * base[i];
        else assign product[i+1] = product[i];
    end
    if (B_SIGNED && _TECHMAP_CONSTVAL_B_[B_WIDTH-1])
        assign Y = (base[0] == 1) ? 1 :
                   (A_SIGNED && (&base[0])) ? (_TECHMAP_CONSTVAL_B_[0] ? -1 : 1) : 0;
    else assign Y = product[B_WIDTH];
endmodule
"""


def _synth_comb_to_aig(yosys_cmd, env, verilog_path, aig_path, timeout=None):
    """Synthesize combinational Verilog to AIG, rejecting any inferred latches or FFs."""
    (verilog_path.parent / "power.v").write_text(_POWER_MAP, encoding="ascii")
    script = (
        f"read_verilog {verilog_path.name}; "
        "hierarchy -check -top top; "
        "proc; flatten; opt_clean; check -assert; "
        "select -assert-none t:$dff* t:$dlatch* t:$adff* t:$aldff* t:$dffsr* t:$latch*; "
        "opt -fast; techmap -autoproc -map power.v; opt; techmap; opt; "
        f"aigmap; opt -fast; write_aiger -zinit {aig_path.name}; "
        f"write_aiger -zinit -symbols {aig_path.stem}.named"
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
        err_ln = next((ln for ln in log if "ERROR" in ln), log[-1] if log else "yosys synthesis failed")
        return False, err_ln.strip()
    with open(aig_path, "rb") as f:
        hdr = f.readline().decode("ascii", "replace").split()
    if len(hdr) < 6 or hdr[0] != "aig":
        return False, "malformed AIGER header"
    if int(hdr[3]) != 0:
        return False, f"non-combinational circuit: {hdr[3]} latches inferred"
    return True, "ok"


def port_indices(original, named):
    """Parse the symbol table between the original AND stream and its comment.

    Yosys omits constant outputs from its separate -map file. The AIGER
    symbol table labels every pin, including aliases and constants. The
    adapter has already checked identical Verilog bit ranges and directions.
    """
    source = BytesIO(original)
    kind, _, inputs, latches, outputs, gates = source.readline().split()
    if kind != b"aig" or int(latches) or min(int(inputs), int(outputs), int(gates)) < 0:
        raise ValueError("Expected a combinational AIG")
    for _ in range(int(outputs)):
        int(source.readline())
    for _ in range(2 * int(gates)):
        delta(source)
    end = source.tell()
    comment = source.read()
    if (not comment.startswith(b"c\n") or not named.startswith(original[:end])
            or not named.endswith(comment) or len(named) < len(original)):
        raise ValueError("AIG differs from its labeled copy")
    ports = {"input": {}, "output": {}}
    for line in named[end:-len(comment)].decode().splitlines():
        pin, label = line.split(maxsplit=1)
        pins = ports[{"i": "input", "o": "output"}[pin[0]]]
        if label in pins or not pin[1:].isdecimal():
            raise ValueError("Invalid AIG primary pin")
        pins[label] = int(pin[1:])
    for direction, count in (("input", inputs), ("output", outputs)):
        if sorted(ports[direction].values()) != list(range(int(count))):
            raise ValueError("Incomplete AIG symbol table")
    return ports


def delta(source):
    value = 0
    for shift in range(0, 63, 7):
        byte = source.read(1)
        if not byte:
            raise ValueError("Truncated AIGER delta")
        value |= (byte[0] & 127) << shift
        if byte[0] < 128:
            return value
    raise ValueError("Oversized AIGER delta")


def append_delta(out, value):
    while value >= 128:
        out.append(128 | (value & 127))
        value >>= 7
    out.append(value)


def aligned_aig(aig, ports, order):
    """Renumber primary inputs, retaining every AND and every edge polarity.

    Yosys 0.33 can enumerate AIG inputs in wire creation order even when the
    two modules have identical Verilog port lists. ABC compares anonymous pins by position.
    Order both networks by the same (port name, bit index) labels.
    """
    source = BytesIO(aig.read_bytes())
    header = source.readline()
    kind, m, n, latches, outputs, gates = header.split()
    size, count, out_count = int(m), int(n), int(outputs)
    if kind != b"aig" or int(latches) or size != count + int(gates):
        raise ValueError("Expected a combinational binary AIG")
    if (set(order["input"]) != ports["input"].keys() or set(order["output"]) != ports["output"].keys()
            or len(order["input"]) != count or len(order["output"]) != out_count):
        raise ValueError("Incomplete AIG port map")
    permutation = [0] * (count + 1)
    for new, label in enumerate(order["input"], 1):
        permutation[ports["input"][label] + 1] = new

    def rename(literal):
        index = literal >> 1
        if index > count:
            return literal
        return 2 * permutation[index] + (literal & 1)

    original = [int(source.readline()) for _ in range(out_count)]
    reordered = [original[ports["output"][key]] for key in order["output"]]
    # Preserve repeated wires, edge polarities, direct inputs and constants.
    if Counter(reordered) != Counter(original) or any(x < 0 or x > 2 * size + 1 for x in original):
        raise ValueError("Output map did not account for every AIG output")
    if original == reordered and permutation == list(range(count + 1)):
        return aig
    data = bytearray(header)
    for value in reordered:
        data.extend(f"{rename(value)}\n".encode("ascii"))
    for i in range(count + 1, size + 1):
        node = i * 2
        high = node - delta(source)
        low = high - delta(source)
        if not 0 <= low <= high < node:
            raise ValueError("Invalid AIG fan-in")
        x, y = sorted((rename(low), rename(high)))
        append_delta(data, node - y)
        append_delta(data, y - x)
    result = aig.with_suffix(".aligned.aig")
    result.write_bytes(data)
    return result


def aligned_pair(gold, gate):
    left, right = (port_indices(aig.read_bytes(), aig.with_suffix(".named").read_bytes())
                   for aig in (gold, gate))
    order = {direction: sorted(pins, key=pins.get) for direction, pins in left.items()}
    return aligned_aig(gold, left, order), aligned_aig(gate, right, order)


def _run_cec(abc_cmd, env, gold_aig, gate_aig):
    p = subprocess.run(
        abc_cmd + ["-c", f"cec {gold_aig.name} {gate_aig.name}"],
        cwd=gold_aig.parent,
        env=env,
        capture_output=True,
        text=True,
        errors="replace",
    )
    lines = (p.stdout + p.stderr).strip().splitlines()
    if p.returncode == 0:
        for ln in lines:
            if re.match(r"^Networks are equivalent[. ]", ln):
                return True, "ABC cec"
            if ln.startswith("Networks are NOT EQUIVALENT."):
                return False, ln.strip()
    return None, (lines[-1] if lines else f"ABC produced no verdict (rc={p.returncode})")


def score(case, out_dir, spec=None):
    # 1. Verify trusted input and formal tools BEFORE reading untrusted output
    gold_path = _resolve_gold_path(case)
    if not os.path.isfile(gold_path) or not os.access(gold_path, os.R_OK):
        return _err("JUDGE_ERROR", f"missing or unreadable trusted input: {gold_path}")

    yosys_cmd, abc_cmd, env = _find_yosys_abc()
    if not yosys_cmd or not abc_cmd:
        return _err("JUDGE_ERROR", "yosys / yosys-abc formal tools unavailable")

    try:
        with open(gold_path, encoding="utf-8", errors="replace") as f:
            gold_text = f.read()
        gold_ports = _extract_ports_from_gold(gold_text)
        baseline_cost, input_gate_count = _compute_primitive_baseline_cost(gold_text)
    except Exception as exc:
        return _err("JUDGE_ERROR", f"failed to inspect trusted input {gold_path}: {exc}")

    # 2. Validate untrusted output shape
    entry = ((spec or {}).get("run") or {}).get("entry_output", "top_rtl.v")
    rtl_path = os.path.join(out_dir, entry)
    try:
        st = os.lstat(rtl_path)
    except FileNotFoundError:
        return _err("NO_OUTPUT", f"missing {entry}")
    except OSError as exc:
        return _err("INVALID", f"cannot stat {entry}: {exc}")

    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        return _err("INVALID", f"{entry} must be a regular file (not symlink/FIFO/directory)")
    if st.st_size == 0:
        return _err("INVALID", f"{entry} is empty")

    try:
        with open(rtl_path, encoding="utf-8") as f:
            rtl_text = f.read()
    except (OSError, UnicodeDecodeError) as exc:
        return _err("INVALID", f"cannot read {entry} as UTF-8 Verilog: {exc}")

    # 3. Lexical Appendix B check + Yosys AST elaboration + interface & cost check
    try:
        _check_lexical_whitelist(rtl_text)
    except ValueError as exc:
        return _err("INVALID", f"disallowed Verilog construct: {exc}")

    with tempfile.TemporaryDirectory(prefix="iccad22a_") as td:
        tmp = Path(td)
        gold_v = tmp / "gold.v"
        gate_v = tmp / "gate.v"
        gold_aig = tmp / "gold.aig"
        gate_aig = tmp / "gate.aig"
        gold_v.write_text(gold_text, encoding="utf-8")
        gate_v.write_text(rtl_text, encoding="utf-8")

        try:
            ast1, ast2 = _dump_asts(yosys_cmd, env, gate_v)
            top_ast2 = next((m for m in ast2 if m.name == "top"), None)
            if top_ast2 is None:
                return _err("INVALID", "output RTL must define module 'top'")
            sub_ports = _extract_ports_from_ast2_top(top_ast2)
            if sub_ports != gold_ports:
                return _err(
                    "INVALID",
                    "primary input/output port names, order, directions, and bit ranges must match top_primitive.v",
                )
            rtl_cost, cost_breakdown = _compute_rtl_cost(ast1, ast2)
        except (ValueError, RecursionError) as exc:
            return _err("INVALID", f"invalid RTL or cost violation: {exc}")

        # Apply the contest's exact 70% threshold before the unbounded proof.
        if baseline_cost <= 0:
            return _err("JUDGE_ERROR", "nonpositive reference cost")
        reduction_rate = (1.0 - rtl_cost / baseline_cost) * 100.0
        if 10 * rtl_cost > 3 * baseline_cost:
            return _err("INVALID", f"reduction_rate {reduction_rate:.2f}% is below the mandatory 70% threshold "
                                   f"(rtl_cost={rtl_cost}, baseline_cost={baseline_cost})")

        # 4. Synthesize gold & submitted RTL to combinational AIGs and prove CEC
        gold_ok, gold_msg = _synth_comb_to_aig(yosys_cmd, env, gold_v, gold_aig)
        if not gold_ok:
            return _err("JUDGE_ERROR", f"gold synthesis failed: {gold_msg}")

        gate_ok, gate_msg = _synth_comb_to_aig(yosys_cmd, env, gate_v, gate_aig)
        if not gate_ok:
            ref_v = tmp / "ref.v"
            ref_v.write_text("module top(a, o); input a; output o; assign o = a; endmodule\n", encoding="utf-8")
            ctrl_ok, _ = _synth_comb_to_aig(yosys_cmd, env, ref_v, tmp / "ref.aig", timeout=CONTROL_TIMEOUT_S)
            return _err("INVALID" if ctrl_ok else "JUDGE_ERROR", f"RTL synthesis failed: {gate_msg}")

        try:
            reference, candidate = aligned_pair(gold_aig, gate_aig)
        except (OSError, IndexError, KeyError, ValueError) as exc:
            return _err("JUDGE_ERROR", f"cannot establish primary pin correspondence: {exc}")
        eq, cec_msg = _run_cec(abc_cmd, env, reference, candidate)
        if eq is None:
            return _err("JUDGE_ERROR", f"CEC inconclusive: {cec_msg}")
        if not eq:
            return _err("INVALID", f"output RTL is not functionally equivalent to input netlist: {cec_msg}")

    return {
        "status": "VALID",
        "objective": rtl_cost,
        "legal": True,
        "spec_constraint_valid": True,
        "detail": {
            "equivalence": cec_msg,
            "rtl_cost": rtl_cost,
            "baseline_cost": baseline_cost,
            "input_primitive_gates": input_gate_count,
            "reduction_rate_pct": round(reduction_rate, 4),
            "breakdown": cost_breakdown,
        },
    }
