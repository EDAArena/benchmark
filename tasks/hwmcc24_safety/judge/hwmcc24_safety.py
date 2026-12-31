"""HWMCC 2024 Bit-Level Single Safety Model Checking with Mandatory Certificates adapter.

Validates trusted inputs (`<case>.aig` and the official static Certifaiger +
aigsim + CaDiCaL + lrat-trim proof-checking suite) first, checks output shape on
`certificate.out`, and dispatches:
  * Line 1 == `1`: unsafe (`sat`) AIGER witness trace verified via `check_sat` (`aigsim`)
  * Line 1 starts with `aig ` or `aag `: safe (`unsat`) Certifaiger witness circuit
    verified via `check_unsat` (`certifaiger` + `aigsplit` + `aigtocnf` + `cadical --lrat`
    + `lrat-trim`).
"""

import os
import re
import stat
import subprocess
import tempfile


ROOT = "/opt/eda-benchmark/evidence"
BASE = os.path.join(ROOT, "work/bench/hwmcc24_safety")
CHECKER_DIR = os.path.join(BASE, "checker")

REQUIRED_TOOLS = (
    "certifaiger",
    "aigsim",
    "aigsplit",
    "aigtocnf",
    "cadical",
    "lrat-trim",
    "runlim",
    "limit",
    "check_sat",
    "check_unsat",
    "check",
)


def _err(status, detail, objective=None):
    return dict(
        status=status,
        objective=objective,
        legal=None,
        spec_constraint_valid=None,
        detail=detail,
    )


def _invalid(detail):
    return dict(
        status="INVALID",
        objective=None,
        legal=False,
        spec_constraint_valid=False,
        detail=detail,
    )


def _resolve_file(raw):
    if not raw:
        return None
    if os.path.isfile(raw):
        return raw
    if not os.path.isabs(raw):
        for prefix in (ROOT, os.path.dirname(os.path.dirname(os.path.dirname(BASE)))):
            cand = os.path.join(prefix, raw)
            if os.path.isfile(cand):
                return cand
    return None


def _check_aigsim_safety_witness(model_path, trace_path, aigsim_bin, timeout_s):
    """Run aigsim directly to ensure the trace witnesses bad-state property b0 (not only justice)."""
    with open(model_path, "rb") as f:
        hdr_parts = f.readline().decode("ascii", errors="replace").strip().split()
    if len(hdr_parts) < 6 or hdr_parts[0] not in ("aig", "aag"):
        raise RuntimeError(f"Trusted model is not valid AIGER: {model_path}")
    num_bad = int(hdr_parts[6]) if len(hdr_parts) > 6 else 0
    inputs, latches = map(int, hdr_parts[2:4])
    with open(trace_path, "rb") as trace:
        trace.readline()
        if trace.readline().rstrip(b"\r\n") != b"b0":
            return False, "The certificate must target b0"
        frames = 0
        for raw in trace:
            bits = raw.rstrip(b"\r\n")
            if bits == b".":
                if frames < 2 or any(line.strip() for line in trace):
                    return False, "Submit exactly one nonempty trace"
                break
            width = latches if frames == 0 else inputs
            if len(bits) != width or bits.strip(b"01x"):
                return False, "Malformed latch state or input assignment"
            frames += 1
        else:
            return False, "Missing end of trace"
    cmd = [aigsim_bin]
    if num_bad == 0:
        cmd.append("-m")
    cmd.extend(["-w", "-2", model_path, trace_path])
    res = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        errors="replace",
        timeout=timeout_s,
    )
    if res.returncode != 0:
        msg = (res.stderr or res.stdout or "").strip().splitlines()
        tail = msg[-1] if msg else f"exit {res.returncode}"
        return False, f"aigsim rejected SAT witness trace: {tail}"
    # Require bad-state property b0 to be witnessed
    if not re.search(r"Trace is a witness for:\s*\{[^}]*\bb0\b", res.stdout):
        return False, "SAT trace did not trigger safety bad-state property b0"
    return True, "Valid AIGER counterexample trace verified by aigsim (b0 triggered)"


def score(case, output_dir, spec):
    # 1. Verify trusted tools and benchmark model FIRST
    if not CHECKER_DIR or not os.path.isdir(CHECKER_DIR):
        return _err("JUDGE_ERROR", f"Certificate checker directory missing: {CHECKER_DIR}")
    for tool in REQUIRED_TOOLS:
        tpath = os.path.join(CHECKER_DIR, tool)
        if not os.path.isfile(tpath) or not os.access(tpath, os.X_OK):
            return _err("JUDGE_ERROR", f"Trusted checker executable missing: {tpath}")

    raw_in = case.get("input") or os.path.join(BASE, "cases", f"{case['id']}.aig")
    model_path = _resolve_file(raw_in)
    if not model_path or not os.access(model_path, os.R_OK):
        return _err("JUDGE_ERROR", f"Trusted AIGER model missing or unreadable: {raw_in}")

    # 2. Validate contestant output shape
    entry = spec.get("run", {}).get("entry_output", "certificate.out")
    out_path = os.path.join(output_dir, entry)

    try:
        st = os.lstat(out_path)
    except FileNotFoundError:
        if os.path.isdir(output_dir) and not os.access(output_dir, os.X_OK):
            return _invalid(f"Output directory {output_dir!r} is not searchable")
        return _err("NO_OUTPUT", f"Missing output certificate {entry}")
    except PermissionError:
        return _invalid(f"Output path {entry!r} cannot be inspected (unsearchable parent)")
    except OSError as exc:
        return _invalid(f"Cannot stat output {entry!r}: {exc}")

    if not stat.S_ISREG(st.st_mode):
        shape = "is a directory" if stat.S_ISDIR(st.st_mode) else "is not a regular file"
        return _invalid(f"Output {entry!r} {shape}")
    if not os.access(out_path, os.R_OK):
        return _invalid(f"Output {entry!r} is not readable")
    if st.st_size == 0:
        return _invalid(f"Output {entry!r} is empty")

    # 3. Inspect certificate header and dispatch official checker
    try:
        with open(out_path, "rb") as f:
            first_line = f.readline(512)
    except OSError as exc:
        return _invalid(f"Failed to read output {entry!r}: {exc}")

    judge_timeout = int((spec.get("limits") or {}).get("judge_time_s") or 36000)
    first_stripped = first_line.rstrip(b"\r\n")

    if first_stripped == b"1":
        # Unsafe (SAT) counterexample trace -> check with aigsim
        try:
            ok, msg = _check_aigsim_safety_witness(
                model_path,
                out_path,
                os.path.join(CHECKER_DIR, "aigsim"),
                judge_timeout,
            )
        except subprocess.TimeoutExpired:
            return _invalid(f"SAT witness simulation exceeded {judge_timeout}s")
        except Exception as exc:
            return _err("JUDGE_ERROR", f"Unexpected error running aigsim: {exc}")

        if not ok:
            return _invalid(msg)
        return dict(
            status="VALID",
            objective=1,
            legal=True,
            spec_constraint_valid=True,
            verdict="sat",
            certificate_type="aiger_witness_trace",
            detail=msg,
        )

    if first_line.startswith((b"aig ", b"aag ")):
        # Safe (UNSAT) inductive witness circuit -> check with Certifaiger + CaDiCaL + lrat-trim
        with tempfile.TemporaryDirectory() as td:
            env = os.environ.copy()
            env["TMPDIR"] = td
            try:
                res = subprocess.run(
                    [os.path.join(CHECKER_DIR, "check_unsat"), model_path, out_path],
                    capture_output=True,
                    text=True,
                    errors="replace",
                    env=env,
                    timeout=judge_timeout,
                )
            except subprocess.TimeoutExpired:
                return _invalid(f"UNSAT certificate verification exceeded {judge_timeout}s")
            except Exception as exc:
                return _err("JUDGE_ERROR", f"Unexpected error running check_unsat: {exc}")

        if res.returncode != 0 or "Certificate check passed" not in res.stdout:
            combined = ((res.stdout or "") + "\n" + (res.stderr or "")).strip().splitlines()
            err_lines = [l for l in combined if "Error" in l or "failed" in l or "certifaiger:" in l]
            tail = err_lines[-1] if err_lines else (combined[-1] if combined else f"exit {res.returncode}")
            return _invalid(f"Certifaiger rejected UNSAT certificate: {tail}")

        return dict(
            status="VALID",
            objective=1,
            legal=True,
            spec_constraint_valid=True,
            verdict="unsat",
            certificate_type="certifaiger_lrat",
            detail="Valid Certifaiger inductive witness circuit verified with CaDiCaL + LRAT proof checking",
        )

    return _invalid(
        "Unrecognized certificate header: expected '1' (AIGER counterexample trace for unsafe/sat) "
        "or 'aig '/'aag ' (Certifaiger inductive witness circuit for safe/unsat)"
    )
