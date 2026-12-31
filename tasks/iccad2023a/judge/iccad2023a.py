"""Adapter and formal Boolean-matching judge for ICCAD 2023 Problem A.

Problem A: Multi-bit Large-scale Boolean Matching (Cadence).
Given two flat combinational gate-level Verilog circuits (`circuit_1.v` and
`circuit_2.v`) and advisory multi-bit bus groupings (`input`), a submission
outputs `<match>` (`match.out`) containing `INGROUP`, `OUTGROUP`, and
`CONSTGROUP` blocks.

Official rules (`cad_contest_2023_a_v08_20230413.pdf` §3.3–§4 & Q&A A1–A26):
  1. Every primary input/output port of Circuit I and Circuit II may appear in
     at most one group across the entire `<match>` file.
  2. Each `INGROUP` (and each `OUTGROUP`) must contain **exactly one** port
     from Circuit I and **at least one** port from Circuit II, with phase `+`
     or `-`.
  3. `CONSTGROUP` binds only primary input ports of Circuit II to constants:
     `+ <port>` binds `<port>` to `1'b0`, and `- <port>` binds `<port>` to
     `1'b1` (§3.3 p.5).
  4. Unmatched input ports of Circuit I or Circuit II remain independent free
     primary inputs (Q&A A12).
  5. An `OUTGROUP` with 1 Circuit-I port and `k` Circuit-II ports is verified
     equivalent iff all `k` Circuit-II ports equal the Circuit-I port (respecting
     `+`/`-` polarities) for all assignments to all free inputs; if verified, it
     awards `1 + k` matched-port points, otherwise `0` points.
  6. `max_pts = #outputs(Circuit I) + #outputs(Circuit II)`, and per-benchmark
     score is `100.0 * points / max_pts` (requiring `points > 0`).
"""

import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile

ROOT = "/opt/eda-benchmark/evidence"
BASE = os.path.join(ROOT, "work/bench/iccad2023a")

HOST_JUDGE_TOOLS = Path(
    "/eda-judge-tools"
)

_GROUP_LINE_RE = re.compile(r"^\s*([12])\s*([+-])\s*([A-Za-z_][A-Za-z0-9_$]*)\s*$")
_CONST_LINE_RE = re.compile(r"^\s*([+-])\s*([A-Za-z_][A-Za-z0-9_$]*)\s*$")


def _err(status, detail):
    return {
        "status": status,
        "objective": None,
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


def _resolve_case_dir(case):
    cid = case["id"]
    inp = case.get("input") or os.path.join(BASE, cid)
    if os.path.isfile(inp):
        inp = os.path.dirname(inp)
    if not os.path.isabs(inp) and not os.path.isdir(inp):
        inp = os.path.join(BASE, cid)
    return inp


def _read_scalar_ports(verilog_text):
    no_comment = re.sub(r"//[^\n]*|/\*.*?\*/", " ", verilog_text, flags=re.DOTALL)
    m_hdr = re.search(r"\bmodule\s+top\s*\(([^)]*)\)\s*;", no_comment)
    if not m_hdr:
        raise ValueError("cannot find module top header")
    inputs = []
    outputs = []
    for stmt in no_comment[m_hdr.end():].split(";"):
        s = stmt.strip()
        if s.startswith("input") and (len(s) == 5 or not s[5].isalnum() and s[5] != "_"):
            inputs.extend(p.strip() for p in s[5:].split(",") if p.strip())
        elif s.startswith("output") and (len(s) == 6 or not s[6].isalnum() and s[6] != "_"):
            outputs.extend(p.strip() for p in s[6:].split(",") if p.strip())
    return inputs, outputs


def _parse_match_file(text, c1_in, c1_out, c2_in, c2_out):
    """Parse and validate INGROUP, OUTGROUP, and CONSTGROUP blocks."""
    c1_in_set, c1_out_set = set(c1_in), set(c1_out)
    c2_in_set, c2_out_set = set(c2_in), set(c2_out)

    used_c1_in = set()
    used_c2_in = set()
    used_c1_out = set()
    used_c2_out = set()

    ingroups = []    # list of ((sign1, p1), [(sign2, p2), ...])
    outgroups = []   # list of ((sign1, p1), [(sign2, p2), ...])
    const_binds = {} # p2 -> "1'b0" (for +) or "1'b1" (for -)

    lines = text.splitlines()
    i = 0
    n = len(lines)
    while i < n:
        raw = lines[i].strip()
        i += 1
        if not raw:
            continue
        kw = raw.upper()
        if kw in ("INGROUP", "OUTGROUP"):
            is_in = kw == "INGROUP"
            c1_entries = []
            c2_entries = []
            closed = False
            while i < n:
                ln = lines[i].strip()
                i += 1
                if not ln:
                    continue
                if ln.upper() == "END":
                    closed = True
                    break
                m = _GROUP_LINE_RE.match(ln)
                if not m:
                    raise ValueError(f"malformed {kw} entry {ln!r} at line {i}")
                cir, sign, pname = int(m.group(1)), m.group(2), m.group(3)
                if cir == 1:
                    valid_set = c1_in_set if is_in else c1_out_set
                    used_set = used_c1_in if is_in else used_c1_out
                    if pname not in valid_set:
                        raise ValueError(f"port {pname!r} is not a primary {'input' if is_in else 'output'} of Circuit 1")
                    if pname in used_set:
                        raise ValueError(f"Circuit 1 port {pname!r} appears in multiple groups")
                    used_set.add(pname)
                    c1_entries.append((sign, pname))
                else:
                    valid_set = c2_in_set if is_in else c2_out_set
                    used_set = used_c2_in if is_in else used_c2_out
                    if pname not in valid_set:
                        raise ValueError(f"port {pname!r} is not a primary {'input' if is_in else 'output'} of Circuit 2")
                    if pname in used_set:
                        raise ValueError(f"Circuit 2 port {pname!r} appears in multiple groups")
                    used_set.add(pname)
                    c2_entries.append((sign, pname))
            if not closed:
                raise ValueError(f"unterminated {kw} block (missing END)")
            if len(c1_entries) != 1:
                raise ValueError(f"each {kw} must contain exactly one port from Circuit 1 (got {len(c1_entries)})")
            if not c2_entries:
                raise ValueError(f"each {kw} must contain at least one port from Circuit 2")
            if is_in:
                ingroups.append((c1_entries[0], c2_entries))
            else:
                outgroups.append((c1_entries[0], c2_entries))
        elif kw == "CONSTGROUP":
            closed = False
            while i < n:
                ln = lines[i].strip()
                i += 1
                if not ln:
                    continue
                if ln.upper() == "END":
                    closed = True
                    break
                m = _CONST_LINE_RE.match(ln)
                if not m:
                    raise ValueError(f"malformed CONSTGROUP entry {ln!r} at line {i}")
                sign, pname = m.group(1), m.group(2)
                if pname not in c2_in_set:
                    raise ValueError(f"CONSTGROUP port {pname!r} is not a primary input of Circuit 2")
                if pname in used_c2_in:
                    raise ValueError(f"Circuit 2 input port {pname!r} appears in multiple groups")
                used_c2_in.add(pname)
                # Spec §3.3 p.5: '+ <name>' binds to 1'b0; '- <name>' binds to 1'b1
                const_binds[pname] = "1'b0" if sign == "+" else "1'b1"
            if not closed:
                raise ValueError("unterminated CONSTGROUP block (missing END)")
        else:
            raise ValueError(f"unexpected line outside group block: {raw!r}")

    return ingroups, outgroups, const_binds


def _rename_top_module(verilog_text, new_name):
    return re.sub(r"\bmodule\s+top\b", f"module {new_name}", verilog_text, count=1)


def _build_miter_verilog(c1_text, c2_text, c1_in, c1_out, c2_in, c2_out, ingroups, outgroups, const_binds):
    """Construct single multi-output miter where output `_d{r}` == 0 iff OUTGROUP r holds."""
    c2_in_expr = {}
    for (s1, p1), c2_list in ingroups:
        for s2, p2 in c2_list:
            c2_in_expr[p2] = f"_c1_pi_{p1}" if s1 == s2 else f"(~_c1_pi_{p1})"
    for p2, cval in const_binds.items():
        c2_in_expr[p2] = cval

    free_pis = [f"_c1_pi_{p1}" for p1 in c1_in]
    for p2 in c2_in:
        if p2 not in c2_in_expr:
            free_py = f"_c2_free_{p2}"
            free_pis.append(free_py)
            c2_in_expr[p2] = free_py

    diff_outs = [f"_diff_{r}" for r in range(len(outgroups))]
    hdr_ports = ", ".join(free_pis + diff_outs)

    lines = [
        _rename_top_module(c1_text, "_cir1_mod"),
        "",
        _rename_top_module(c2_text, "_cir2_mod"),
        "",
        f"module _miter_top ({hdr_ports});",
    ]
    if free_pis:
        for idx in range(0, len(free_pis), 16):
            lines.append("  input " + ", ".join(free_pis[idx:idx + 16]) + ";")
    for idx in range(0, len(diff_outs), 16):
        lines.append("  output " + ", ".join(diff_outs[idx:idx + 16]) + ";")

    c1_po_wires = [f"_c1_po_{p}" for p in c1_out]
    c2_po_wires = [f"_c2_po_{p}" for p in c2_out]
    c2_pi_wires = [f"_c2_pi_{p}" for p in c2_in]
    for arr in (c1_po_wires, c2_po_wires, c2_pi_wires):
        for idx in range(0, len(arr), 16):
            lines.append("  wire " + ", ".join(arr[idx:idx + 16]) + ";")

    for p2 in c2_in:
        lines.append(f"  assign _c2_pi_{p2} = {c2_in_expr[p2]};")

    c1_conns = [f".{p}(_c1_pi_{p})" for p in c1_in] + [f".{p}(_c1_po_{p})" for p in c1_out]
    c2_conns = [f".{p}(_c2_pi_{p})" for p in c2_in] + [f".{p}(_c2_po_{p})" for p in c2_out]
    lines.append(f"  _cir1_mod U1 ({', '.join(c1_conns)});")
    lines.append(f"  _cir2_mod U2 ({', '.join(c2_conns)});")

    for r, ((s1, p1), c2_list) in enumerate(outgroups):
        e1 = f"_c1_po_{p1}" if s1 == "+" else f"(~_c1_po_{p1})"
        terms = []
        for s2, p2 in c2_list:
            e2 = f"_c2_po_{p2}" if s2 == "+" else f"(~_c2_po_{p2})"
            terms.append(f"({e1} ^ {e2})")
        lines.append(f"  assign _diff_{r} = {' | '.join(terms)};")

    lines.append("endmodule\n")
    return "\n".join(lines)


def _verify_miter_outputs(yosys_cmd, abc_cmd, env, miter_v_text, num_groups, tmp):
    """Return list[bool] indicating which of the `num_groups` miter outputs are identically 0."""
    mv = tmp / "miter.v"
    maig = tmp / "miter.aig"
    saig = tmp / "swept.aig"
    mv.write_text(miter_v_text, encoding="utf-8")

    y_scr = (
        "read_verilog miter.v; hierarchy -check -top _miter_top; "
        "proc; flatten; opt_clean; check -assert; opt -fast; "
        "aigmap; opt -fast; write_aiger -zinit miter.aig"
    )
    py = subprocess.run(yosys_cmd + ["-q", "-p", y_scr], cwd=tmp, env=env, capture_output=True, text=True, errors="replace")
    if py.returncode != 0 or not maig.is_file():
        return None, f"miter synthesis failed: {(py.stdout + py.stderr).strip()[-300:]}"

    pa = subprocess.run(
        abc_cmd + ["-c", "&r miter.aig; &syn2; &fraig -y; &w swept.aig"],
        cwd=tmp,
        env=env,
        capture_output=True,
        text=True,
        errors="replace",
    )
    if pa.returncode != 0 or not saig.is_file():
        return None, f"ABC FRAIG sweep failed: {(pa.stdout + pa.stderr).strip()[-300:]}"

    with open(saig, "rb") as f:
        hdr = f.readline().decode("ascii", "replace").split()
        if len(hdr) < 6 or hdr[0] != "aig" or int(hdr[4]) != num_groups:
            return None, "unexpected AIGER output count after FRAIG sweep"
        po_lits = [int(f.readline().decode("ascii", "replace").strip()) for _ in range(num_groups)]

    results = [False] * num_groups
    unresolved = []
    for idx, lit in enumerate(po_lits):
        if lit == 0:
            results[idx] = True
        elif lit == 1:
            results[idx] = False
        else:
            unresolved.append(idx)

    # Prove any unresolved output cones via ABC `iprove`
    if unresolved:
        scr_lines = []
        for idx in unresolved:
            scr_lines.append(f"read_aiger swept.aig; cone -O {idx}; echo __CONE_{idx}__; iprove")
        scr_path = tmp / "prove.abc"
        scr_path.write_text("\n".join(scr_lines) + "\n", encoding="utf-8")
        pp = subprocess.run(
            abc_cmd + ["-F", "prove.abc"],
            cwd=tmp,
            env=env,
            capture_output=True,
            text=True,
            errors="replace",
        )
        out = pp.stdout + pp.stderr
        for pos, idx in enumerate(unresolved):
            marker = f"__CONE_{idx}__"
            next_marker = f"__CONE_{unresolved[pos + 1]}__" if pos + 1 < len(unresolved) else None
            s_i = out.find(marker)
            if s_i == -1:
                return None, f"ABC iprove missing output for cone {idx}"
            e_i = out.find(next_marker, s_i) if next_marker else len(out)
            chunk = out[s_i:e_i]
            if "UNSATISFIABLE" in chunk:
                results[idx] = True
            elif "SATISFIABLE" in chunk:
                results[idx] = False
            else:
                return None, f"ABC iprove undecided on cone {idx}: {chunk.strip()[-200:]}"

    return results, "ok"


def score(case, out_dir, spec=None):
    # 1. Verify trusted inputs & formal tools BEFORE reading untrusted output
    cdir = _resolve_case_dir(case)
    inp_file = os.path.join(cdir, "input")
    c1_file = os.path.join(cdir, "circuit_1.v")
    c2_file = os.path.join(cdir, "circuit_2.v")
    for lbl, fp in (("input", inp_file), ("circuit_1.v", c1_file), ("circuit_2.v", c2_file)):
        if not os.path.isfile(fp) or not os.access(fp, os.R_OK):
            return _err("JUDGE_ERROR", f"missing or unreadable trusted {lbl}: {fp}")

    yosys_cmd, abc_cmd, env = _find_yosys_abc()
    if not yosys_cmd or not abc_cmd:
        return _err("JUDGE_ERROR", "yosys / yosys-abc formal tools unavailable")

    try:
        with open(c1_file, encoding="utf-8", errors="replace") as f:
            c1_text = f.read()
        with open(c2_file, encoding="utf-8", errors="replace") as f:
            c2_text = f.read()
        c1_in, c1_out = _read_scalar_ports(c1_text)
        c2_in, c2_out = _read_scalar_ports(c2_text)
        max_pts = len(c1_out) + len(c2_out)
        if max_pts <= 0:
            return _err("JUDGE_ERROR", "trusted circuits have zero primary outputs")
    except Exception as exc:
        return _err("JUDGE_ERROR", f"failed to parse trusted circuits: {exc}")

    # 2. Validate untrusted output shape
    entry = ((spec or {}).get("run") or {}).get("entry_output", "match.out")
    match_path = os.path.join(out_dir, entry)
    try:
        st = os.lstat(match_path)
    except FileNotFoundError:
        return _err("NO_OUTPUT", f"missing {entry}")
    except OSError as exc:
        return _err("INVALID", f"cannot stat {entry}: {exc}")

    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        return _err("INVALID", f"{entry} must be a regular file (not symlink/FIFO/directory)")
    if st.st_size == 0:
        return _err("INVALID", f"{entry} is empty")

    try:
        with open(match_path, encoding="utf-8") as f:
            match_text = f.read()
    except (OSError, UnicodeDecodeError) as exc:
        return _err("INVALID", f"cannot read {entry} as UTF-8 text: {exc}")

    # 3. Parse and enforce hard group constraints
    try:
        ingroups, outgroups, const_binds = _parse_match_file(match_text, c1_in, c1_out, c2_in, c2_out)
    except ValueError as exc:
        return _err("INVALID", f"constraint violation in {entry}: {exc}")

    if not outgroups:
        return _err("INVALID", f"{entry} contains zero OUTGROUP blocks")

    # 4. Build formal miter and verify each OUTGROUP
    miter_v = _build_miter_verilog(
        c1_text, c2_text, c1_in, c1_out, c2_in, c2_out, ingroups, outgroups, const_binds
    )
    with tempfile.TemporaryDirectory(prefix="iccad23a_") as td:
        tmp = Path(td)
        verdicts, msg = _verify_miter_outputs(yosys_cmd, abc_cmd, env, miter_v, len(outgroups), tmp)
        if verdicts is None:
            ctrl_v = (
                "module _miter_top(a, _diff_0);\ninput a;\noutput _diff_0;\n"
                "assign _diff_0 = a ^ a;\nendmodule\n"
            )
            ctrl_res, _ = _verify_miter_outputs(yosys_cmd, abc_cmd, env, ctrl_v, 1, tmp)
            return _err("INVALID" if ctrl_res == [True] else "JUDGE_ERROR", msg)

    matched_ports = 0
    verified_groups = 0
    for ok, (_c1_p, c2_list) in zip(verdicts, outgroups):
        if ok:
            verified_groups += 1
            matched_ports += 1 + len(c2_list)

    if matched_ports == 0:
        return _err(
            "INVALID",
            f"0 of {len(outgroups)} OUTGROUP blocks verified functionally equivalent (0 points)",
        )

    score_pct = round(100.0 * matched_ports / max_pts, 6)
    return {
        "status": "VALID",
        "objective": score_pct,
        "legal": True,
        "spec_constraint_valid": True,
        "detail": {
            "score_pct": score_pct,
            "match_ratio": round(matched_ports / max_pts, 6),
            "matched_ports": matched_ports,
            "max_pts": max_pts,
            "verified_outgroups": verified_groups,
            "total_outgroups": len(outgroups),
            "ingroups": len(ingroups),
            "const_bindings": len(const_binds),
        },
    }
