"""Sealed-judge adapter for ICCAD 2019 Problem A (Logic Regression on High Dimensional Boolean Space).

Enforces:
1. Trusted-input validation first (`io_info.txt` + executable `iogen` -> `JUDGE_ERROR` if missing).
2. Untrusted output shape checks (`NO_OUTPUT` / `INVALID` on symlink, directory, FIFO, unreadable, empty).
3. Strict Verilog structural rules per `2019ICCAD_ProblemA_V9_total.pdf` Section IV.C & Update 07.01:
   - Single `module top (...) ... endmodule`
   - Exact `input` and `output` declarations matching `io_info.txt`, no redeclarations
   - Only lowercase built-in primitives:
     * 2-input (counted in objective): `and`, `nand`, `or`, `nor`, `xor`, `xnor`
     * 1-input (uncounted): `buf`, `not`
     * Constant/wire `assign lhs = rhs;`
   - Positional port association only (no `.port(...)`), at most one gate per physical line,
     single driver per output/wire, combinational DAG (no cycles, no undriven nets).
4. Deterministic 100,000-pattern simulation against the official `iogen` binary (64 exhaustive
   patterns for the 6-input `sample` case) using bit-parallel Python big-integers, requiring
   `accuracy >= 0.9999` (`>= 99.99%` full output-vector hit rate).
"""
from __future__ import annotations

from collections import deque
import os
from pathlib import Path
import random
import re
import stat
import subprocess
import tempfile
from typing import Any

TWO_INPUT_GATES = frozenset({"and", "nand", "or", "nor", "xor", "xnor"})
ONE_INPUT_GATES = frozenset({"buf", "not"})
ALL_GATES = TWO_INPUT_GATES | ONE_INPUT_GATES
FORBIDDEN_GATES = frozenset({"inv", "AND", "NAND", "OR", "NOR", "XOR", "XNOR", "NOT", "BUF", "INV"})
IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
CONST0 = frozenset({"1'b0", "1'B0", "0"})
CONST1 = frozenset({"1'b1", "1'B1", "1"})
GATE_LINE_RE = re.compile(r"\b(?:and|nand|or|nor|xor|xnor|buf|not)\b(?:\s+[A-Za-z_][A-Za-z0-9_]*)?\s*\(")

ROOT = os.environ.get("EDA_BENCH_EVIDENCE", "/opt/eda-benchmark/evidence")
BASE = os.path.join(ROOT, "work/bench/iccad2019a")


def _verdict(
    status: str,
    objective: int | float | None = None,
    reason: str = "",
    detail: dict[str, Any] | None = None,
) -> dict[str, Any]:
    legal = True if status == "VALID" else (False if status == "INVALID" else None)
    out: dict[str, Any] = {
        "status": status,
        "objective": objective,
        "legal": legal,
        "spec_constraint_valid": legal,
        "detail": detail or {},
    }
    if reason:
        out["detail"]["reason"] = reason
    return out


def _strip_comments_preserving_lines(src: str) -> str:
    """Remove // and /* ... */ comments while keeping physical line breaks intact."""
    out: list[str] = []
    i = 0
    n = len(src)
    while i < n:
        if src[i] == "/" and i + 1 < n and src[i + 1] == "/":
            i += 2
            while i < n and src[i] != "\n":
                i += 1
        elif src[i] == "/" and i + 1 < n and src[i + 1] == "*":
            out.append(" ")
            i += 2
            while i + 1 < n and not (src[i] == "*" and src[i + 1] == "/"):
                if src[i] == "\n":
                    out.append("\n")
                i += 1
            if i + 1 >= n:
                raise ValueError("unterminated block comment")
            i += 2
        else:
            out.append(src[i])
            i += 1
    return "".join(out)


def _parse_and_check_verilog(
    src: str,
    in_vars: list[str],
    out_vars: list[str],
) -> tuple[list[tuple[str, str, tuple[str, ...]]], int, int]:
    """Parse strict Update 07.01 Verilog and return topologically sorted operations,
    (two_input_gate_count, buf_not_count). Raises ValueError on any violation."""
    clean = _strip_comments_preserving_lines(src)

    # Update 07.01 Rule 6: primitive gates must be written on separated lines.
    for lineno, line in enumerate(clean.splitlines(), 1):
        if len(GATE_LINE_RE.findall(line)) > 1:
            raise ValueError(f"line {lineno}: multiple primitive gates on a single line")

    # Must contain exactly one module `top` ... `endmodule`
    end_matches = list(re.finditer(r"\bendmodule\b", clean))
    if len(end_matches) != 1:
        raise ValueError("circuit.v must contain exactly one module ending with 'endmodule'")
    after_end = clean[end_matches[0].end() :].strip()
    if after_end:
        raise ValueError("unexpected tokens after endmodule")
    body_text = clean[: end_matches[0].start()].strip()

    stmts = [s.strip() for s in body_text.split(";")]
    if not stmts or stmts[-1] != "":
        raise ValueError("missing semicolon before endmodule")
    stmts = [s for s in stmts[:-1] if s]
    if not stmts:
        raise ValueError("empty module")

    # Header: module top ( ... )
    m_hdr = re.match(r"^module\s+([A-Za-z_][A-Za-z0-9_]*)\s*\(([^)]*)\)\s*$", stmts[0], re.DOTALL)
    if not m_hdr:
        raise ValueError("invalid module header; expected 'module top ( ... );'")
    mod_name, port_blob = m_hdr.group(1), m_hdr.group(2)
    if mod_name != "top":
        raise ValueError(f"Update 07.01 Rule 1: module must be named 'top', got '{mod_name}'")
    hdr_ports = [p.strip() for p in port_blob.split(",")]
    expected_ports = set(in_vars) | set(out_vars)
    if len(hdr_ports) != len(set(hdr_ports)) or set(hdr_ports) != expected_ports:
        raise ValueError("module top port list does not match io_info.txt inputs and outputs")

    decl_inputs: set[str] = set()
    decl_outputs: set[str] = set()
    decl_wires: set[str] = set()
    all_declared: set[str] = set()
    instances: set[str] = set()

    raw_ops: list[tuple[str, str, tuple[str, ...]]] = []
    two_in_count = 0
    buf_not_count = 0

    for st in stmts[1:]:
        if "." in st:
            raise ValueError("Update 07.01 Rule 5: named port association or hierarchical reference is forbidden")

        m_decl = re.match(r"^(input|output|wire)\b(.*)$", st, re.DOTALL)
        if m_decl:
            kind, rest = m_decl.group(1), m_decl.group(2).strip()
            if not rest:
                raise ValueError(f"empty {kind} declaration")
            names = [x.strip() for x in rest.split(",")]
            for nm in names:
                if not IDENT_RE.match(nm):
                    raise ValueError(f"invalid identifier '{nm}' in {kind} declaration")
                if nm in all_declared or nm in instances:
                    raise ValueError(f"Update 07.01 Rule 7: redeclared identifier '{nm}'")
                all_declared.add(nm)
                if kind == "input":
                    decl_inputs.add(nm)
                elif kind == "output":
                    decl_outputs.add(nm)
                else:
                    decl_wires.add(nm)
            continue

        m_assign = re.match(r"^assign\s+([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(\S+)\s*$", st)
        if m_assign:
            lhs, rhs = m_assign.group(1), m_assign.group(2)
            raw_ops.append(("assign", lhs, (rhs,)))
            continue

        m_gate = re.match(
            r"^([A-Za-z_][A-Za-z0-9_]*)(?:\s+([A-Za-z_][A-Za-z0-9_]*))?\s*\(([^()]*)\)\s*$",
            st,
            re.DOTALL,
        )
        if m_gate:
            gtype, instance, arg_blob = m_gate.groups()
            if instance:
                if instance in instances or instance in all_declared:
                    raise ValueError(f"duplicate instance or signal name '{instance}'")
                instances.add(instance)
            if gtype in FORBIDDEN_GATES or gtype not in ALL_GATES:
                raise ValueError(f"Update 07.01 Rule 2: unsupported or uppercase gate type '{gtype}'")
            args = [a.strip() for a in arg_blob.split(",")]
            if not all(args):
                raise ValueError("empty primitive port")
            if gtype in TWO_INPUT_GATES:
                if len(args) != 3:
                    raise ValueError(
                        f"Update 07.01 Rule 4: '{gtype}' must be a 2-input gate (3 ports), got {len(args)} ports"
                    )
                two_in_count += 1
            else:
                if len(args) != 2:
                    raise ValueError(f"'{gtype}' must have 1 input (2 ports), got {len(args)} ports")
                buf_not_count += 1
            out_net = args[0]
            in_nets = tuple(args[1:])
            raw_ops.append((gtype, out_net, in_nets))
            continue

        raise ValueError(f"unsupported Verilog statement: {st[:80]}")

    if decl_inputs != set(in_vars):
        raise ValueError("declared input set does not match io_info.txt")
    if decl_outputs != set(out_vars):
        raise ValueError("declared output set does not match io_info.txt")

    valid_sinks = decl_outputs | decl_wires
    valid_sources = decl_inputs | decl_outputs | decl_wires

    driven_by: dict[str, int] = {}
    for idx, (_op, dst, srcs) in enumerate(raw_ops):
        if not IDENT_RE.match(dst) or dst not in valid_sinks:
            raise ValueError(f"net '{dst}' is not a declared wire or output")
        if dst in driven_by:
            raise ValueError(f"multiple drivers for net '{dst}'")
        driven_by[dst] = idx
        for s in srcs:
            if s in CONST0 or s in CONST1:
                continue
            if not IDENT_RE.match(s) or s not in valid_sources:
                raise ValueError(f"undeclared source net '{s}'")

    for ov in out_vars:
        if ov not in driven_by:
            raise ValueError(f"primary output '{ov}' has no driver")

    # Every non-constant, non-PI source net must itself have a driver.
    for _op, _dst, srcs in raw_ops:
        for s in srcs:
            if s in CONST0 or s in CONST1 or s in decl_inputs:
                continue
            if s not in driven_by:
                raise ValueError(f"internal net '{s}' is used without a driver")

    # Topological sort (Kahn's algorithm) to detect combinational loops.
    n_ops = len(raw_ops)
    indeg = [0] * n_ops
    dependents: list[list[int]] = [[] for _ in range(n_ops)]
    for idx, (_op, _dst, srcs) in enumerate(raw_ops):
        seen_deps: set[int] = set()
        for s in srcs:
            if s in driven_by:
                dep_idx = driven_by[s]
                if dep_idx == idx:
                    raise ValueError(f"self-loop on gate driving '{_dst}'")
                if dep_idx not in seen_deps:
                    seen_deps.add(dep_idx)
                    dependents[dep_idx].append(idx)
                    indeg[idx] += 1

    q = deque(i for i in range(n_ops) if indeg[i] == 0)
    topo_ops: list[tuple[str, str, tuple[str, ...]]] = []
    while q:
        u = q.popleft()
        topo_ops.append(raw_ops[u])
        for v in dependents[u]:
            indeg[v] -= 1
            if indeg[v] == 0:
                q.append(v)

    if len(topo_ops) != n_ops:
        raise ValueError("combinational loop detected in circuit.v")

    return topo_ops, two_in_count, buf_not_count


def _generate_patterns(n_in: int, n_pats: int, seed: bytes) -> list[str]:
    """Generate deterministic test patterns ('0 1 0 ...' rows) for accuracy evaluation."""
    if n_in <= 16 and (1 << n_in) <= n_pats:
        total = 1 << n_in
        return [" ".join("1" if (mask >> (n_in - 1 - b)) & 1 else "0" for b in range(n_in)) for mask in range(total)]

    if not seed or n_pats > 1 << n_in:
        raise ValueError("expected a frozen test seed and a feasible number of input vectors")
    rng = random.Random(seed)
    rows: list[str] = []

    # 1. All-0 and All-1
    rows.append(" ".join(["0"] * n_in))
    rows.append(" ".join(["1"] * n_in))

    # 2. 1-hot and 1-cold patterns
    for i in range(min(n_in, 500)):
        v0 = ["0"] * n_in
        v0[i] = "1"
        rows.append(" ".join(v0))
        v1 = ["1"] * n_in
        v1[i] = "0"
        rows.append(" ".join(v1))

    # 3. Structured block-periodic + multi-density random patterns ("reasonable patterns")
    densities = (0.02, 0.05, 0.10, 0.20, 0.35, 0.50, 0.50, 0.65, 0.80, 0.90, 0.95, 0.98)
    half = max(1, n_in // 2)
    third = max(1, n_in // 3)
    quarter = max(1, n_in // 4)

    rows = list(dict.fromkeys(rows))
    seen = set(rows)
    while len(rows) < n_pats:
        idx = len(rows)
        if idx % 4 == 0:
            period = rng.choice((half, third, quarter, rng.randint(1, half)))
            base = ["1" if rng.getrandbits(1) else "0" for _ in range(period)]
            vec = [base[j % period] for j in range(n_in)]
            flips = rng.choice((0, 0, 1, 2))
            for _ in range(flips):
                pos = rng.randrange(n_in)
                vec[pos] = "0" if vec[pos] == "1" else "1"
            row = " ".join(vec)
        else:
            p = densities[idx % len(densities)]
            row = " ".join("1" if rng.random() < p else "0" for _ in range(n_in))
        while row in seen:
            row = " ".join(f"{rng.getrandbits(n_in):0{n_in}b}")
        seen.add(row)
        rows.append(row)

    return rows[:n_pats]


def _simulate_bit_parallel(
    topo_ops: list[tuple[str, str, tuple[str, ...]]],
    in_vars: list[str],
    out_vars: list[str],
    in_bitvecs: dict[str, int],
    n_pats: int,
) -> dict[str, int]:
    mask = (1 << n_pats) - 1
    vals: dict[str, int] = dict(in_bitvecs)

    def get_val(tok: str) -> int:
        if tok in CONST0:
            return 0
        if tok in CONST1:
            return mask
        return vals[tok]

    for op, dst, srcs in topo_ops:
        if op == "assign" or op == "buf":
            vals[dst] = get_val(srcs[0])
        elif op == "not":
            vals[dst] = (~get_val(srcs[0])) & mask
        elif op == "and":
            vals[dst] = get_val(srcs[0]) & get_val(srcs[1])
        elif op == "nand":
            vals[dst] = (~(get_val(srcs[0]) & get_val(srcs[1]))) & mask
        elif op == "or":
            vals[dst] = get_val(srcs[0]) | get_val(srcs[1])
        elif op == "nor":
            vals[dst] = (~(get_val(srcs[0]) | get_val(srcs[1]))) & mask
        elif op == "xor":
            vals[dst] = get_val(srcs[0]) ^ get_val(srcs[1])
        elif op == "xnor":
            vals[dst] = (~(get_val(srcs[0]) ^ get_val(srcs[1]))) & mask
        else:
            raise ValueError(f"unexpected op {op}")

    return {ov: vals[ov] for ov in out_vars}


def evaluate(
    spec: dict[str, Any],
    case: dict[str, Any],
    output_dir: Path,
    bench_root: Path,
) -> dict[str, Any]:
    # 1. Validate trusted benchmark inputs FIRST.
    io_rel = case.get("input")
    iogen_rel = case.get("input_iogen")
    if not io_rel or not iogen_rel:
        return _verdict("JUDGE_ERROR", reason="case missing input or input_iogen in task.yaml")

    io_path = Path(bench_root) / io_rel
    iogen_path = Path(bench_root) / iogen_rel
    if not io_path.is_file() or not os.access(io_path, os.R_OK):
        return _verdict("JUDGE_ERROR", reason=f"missing trusted io_info.txt: {io_path}")
    if not iogen_path.is_file() or not os.access(iogen_path, os.X_OK):
        return _verdict("JUDGE_ERROR", reason=f"missing or non-executable trusted iogen: {iogen_path}")

    try:
        toks = io_path.read_text(encoding="utf-8").split()
        n_in, n_out = int(toks[0]), int(toks[1])
        if n_in <= 0 or n_out <= 0 or len(toks) != 2 + n_in + n_out:
            return _verdict("JUDGE_ERROR", reason="malformed trusted io_info.txt")
        in_vars = toks[2 : 2 + n_in]
        out_vars = toks[2 + n_in : 2 + n_in + n_out]
    except Exception as exc:
        return _verdict("JUDGE_ERROR", reason=f"failed reading trusted io_info.txt: {exc}")

    # 2. Check untrusted output directory & entry file shape.
    output_dir = Path(output_dir)
    try:
        dir_st = os.lstat(output_dir)
    except FileNotFoundError:
        return _verdict("NO_OUTPUT", reason="output directory does not exist")
    except OSError as exc:
        return _verdict("INVALID", reason=f"cannot stat output directory: {exc}")

    if stat.S_ISLNK(dir_st.st_mode) or not stat.S_ISDIR(dir_st.st_mode) or not os.access(output_dir, os.X_OK):
        return _verdict("INVALID", reason="output directory is not a searchable directory")

    entry_name = case.get("entry_output") or spec.get("run", {}).get("entry_output", "circuit.v")
    out_path = output_dir / entry_name
    try:
        st = os.lstat(out_path)
    except FileNotFoundError:
        return _verdict("NO_OUTPUT", reason=f"missing output file {entry_name}")
    except OSError as exc:
        return _verdict("INVALID", reason=f"cannot stat output file: {exc}")

    if stat.S_ISDIR(st.st_mode):
        return _verdict("INVALID", reason=f"{entry_name} is a directory, not a regular file")
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode) or not os.access(out_path, os.R_OK):
        return _verdict("INVALID", reason=f"{entry_name} must be a readable regular file")
    if st.st_size == 0:
        return _verdict("INVALID", reason=f"{entry_name} is empty")

    try:
        src = out_path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return _verdict("INVALID", reason=f"{entry_name} is not valid UTF-8 text")
    except OSError as exc:
        return _verdict("INVALID", reason=f"failed reading {entry_name}: {exc}")

    # 3. Parse and structurally validate circuit.v.
    try:
        topo_ops, two_in_gates, buf_not_gates = _parse_and_check_verilog(src, in_vars, out_vars)
    except ValueError as exc:
        return _verdict("INVALID", reason=str(exc))

    # 4. Generate deterministic hidden evaluation patterns and query golden iogen.
    target_pats = int(case.get("eval_patterns", 100000))
    try:
        seed = (bench_root / case["pattern_seed"]).read_bytes() if target_pats < 1 << n_in else b""
        pat_rows = _generate_patterns(n_in, target_pats, seed)
    except (KeyError, OSError, ValueError) as exc:
        return _verdict("JUDGE_ERROR", reason=f"invalid test pattern configuration: {exc}")
    n_pats = len(pat_rows)

    with tempfile.TemporaryDirectory(prefix="iccad2019a_judge_") as tmp:
        tmp_dir = Path(tmp)
        in_pat_file = tmp_dir / "in_pat.txt"
        io_rel_file = tmp_dir / "io_rel.txt"
        in_pat_file.write_text(
            f"{n_in} {n_pats}\n" + " ".join(in_vars) + "\n" + "\n".join(pat_rows) + "\n",
            encoding="ascii",
        )
        try:
            proc = subprocess.run(
                [str(iogen_path), str(in_pat_file), str(io_rel_file)],
                capture_output=True,
                text=True,
                check=False,
            )
        except Exception as exc:
            return _verdict("JUDGE_ERROR", reason=f"iogen execution failed: {exc}")

        if proc.returncode != 0 or not io_rel_file.is_file():
            return _verdict(
                "JUDGE_ERROR",
                reason=f"iogen exited with {proc.returncode}: {proc.stderr.strip()[:200]}",
            )

        rel_lines = io_rel_file.read_text(encoding="ascii", errors="replace").splitlines()

    if len(rel_lines) < 2 + n_pats:
        return _verdict("JUDGE_ERROR", reason=f"iogen produced {len(rel_lines)} lines, expected {2 + n_pats}")

    # Pack inputs & golden outputs into n_pats-bit Python integers via fast column transpose.
    in_cols = ["".join(r[2 * i] for r in pat_rows)[::-1] for i in range(n_in)]
    in_bitvecs = {in_vars[i]: int(in_cols[i], 2) for i in range(n_in)}

    data_lines = rel_lines[2 : 2 + n_pats]
    # Each line in io_rel.txt has n_in + n_out space-separated '0'/'1' tokens.
    split_rows = [ln.split() for ln in data_lines]
    if any(len(r) != n_in + n_out for r in split_rows):
        return _verdict("JUDGE_ERROR", reason="malformed row width in iogen output")

    gold_bitvecs = {
        out_vars[j]: int("".join(r[n_in + j] for r in split_rows)[::-1], 2)
        for j in range(n_out)
    }

    sim_bitvecs = _simulate_bit_parallel(topo_ops, in_vars, out_vars, in_bitvecs, n_pats)

    any_diff = 0
    for ov in out_vars:
        any_diff |= sim_bitvecs[ov] ^ gold_bitvecs[ov]

    mismatches = any_diff.bit_count()
    exact_matches = n_pats - mismatches
    accuracy = exact_matches / n_pats

    detail = {
        "two_input_gates": two_in_gates,
        "buf_not_gates": buf_not_gates,
        "accuracy": round(accuracy, 6),
        "exact_matches": exact_matches,
        "n_patterns": n_pats,
    }

    # Official accuracy threshold: >= 99.99% (exact_matches * 10000 >= 9999 * n_pats).
    if exact_matches * 10000 < 9999 * n_pats:
        return _verdict(
            "INVALID",
            objective=None,
            reason=f"accuracy {accuracy * 100:.4f}% ({exact_matches}/{n_pats}) is below required 99.99%",
            detail=detail,
        )

    return _verdict("VALID", objective=two_in_gates, detail=detail)


def _resolve_case_paths(case: dict[str, Any]) -> tuple[Path, Path]:
    cid = str(case.get("basename") or case.get("id") or "")
    raw_in = case.get("input")
    if raw_in and os.path.isabs(str(raw_in)):
        io_p = Path(raw_in)
    elif raw_in and Path(ROOT) / str(raw_in) != Path(str(raw_in)) and (Path(ROOT) / str(raw_in)).exists():
        io_p = Path(ROOT) / str(raw_in)
    else:
        io_p = Path(BASE) / cid / "io_info.txt"

    raw_ig = case.get("input_iogen")
    if raw_ig and os.path.isabs(str(raw_ig)):
        ig_p = Path(raw_ig)
    elif raw_ig and (Path(ROOT) / str(raw_ig)).exists():
        ig_p = Path(ROOT) / str(raw_ig)
    else:
        ig_p = Path(BASE) / cid / "iogen"
    return io_p, ig_p


def score(case: dict[str, Any], output_dir: str | Path, spec: dict[str, Any]) -> dict[str, Any]:
    io_p, ig_p = _resolve_case_paths(case)
    resolved_case = dict(case)
    resolved_case["input"] = str(io_p)
    resolved_case["input_iogen"] = str(ig_p)
    return evaluate(spec, resolved_case, Path(output_dir), Path(ROOT))
