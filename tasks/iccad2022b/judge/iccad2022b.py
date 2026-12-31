"""Score ICCAD 2022 Problem B (3D Placement with D2D Vertical Connections) with the pinned evaluator.

Verified failure modes of `Problem B_evaluator_0719` (measured on case1):
  1. Empty file -> exits 0 and prints `Total HPWL for this design is 0` (P0).
  2. Read-only input or output file -> SIGSEGV (exit -11).
  3. Extra fields on `Inst` (e.g. `Inst C1 0 0 R0`) -> silently ignored and scored.
  4. Nonexistent net names on `Terminal` -> may not be rejected unless spacing collides.

The adapter validates case inputs and evaluator existence first (`JUDGE_ERROR` on
harness defects), enforces output file shape and record grammar before invoking the
binary, stages writable copies into a private temporary directory, and uses a
minimal control (`TopDiePlacement 0 / BottomDiePlacement 0 / NumTerminals 0`, which
reliably elicits `lack of inst:`) on the failure path to distinguish submission
failures (`INVALID`) from evaluator failures (`JUDGE_ERROR` / `JUDGE_TIMEOUT`).
"""

import math
import os
import re
import shutil
import stat
import subprocess
import tempfile

ROOT = "/opt/eda-benchmark/evidence"
BASE = os.path.join(ROOT, "work/bench/iccad2022b")
EVAL = os.path.join(BASE, "ProblemB_evaluator_0719")

SECTIONS = (b"TopDiePlacement", b"BottomDiePlacement", b"NumTerminals")
INTEGER = re.compile(rb"[+-]?[0-9]+")
COUNT = re.compile(rb"(?:\+?[0-9]+|-0+)")

# On every case this complete empty placement gets `lack of inst:`.
CONTROL = b"".join(name + b" 0\n" for name in SECTIONS)
CONTROL_S = 300

SCORE_PREFIX = "Total HPWL for this design is"
SCORE = re.compile(r"Total HPWL for this design is[ \t]+([-+]?[0-9]+(?:\.[0-9]+)?)")
UTIL = re.compile(
    r"\[(TopDie|BottomDie)\]\s*Area\(used/max\):\s*(\d+/\d+)\s*"
    r"Util:\s*(\d+(?:\.\d+)?)\s*Max Util:\s*(\d+(?:\.\d+)?)"
)
PROGRESS = re.compile(
    r"=+|Check .*|Done|Start to check.*|Summery|Summary|\[(TopDie|BottomDie)\].*"
)
REFUSALS = (
    "error input: parse Inst placement result",
    "error input: parse Terminal",
    "error input: inst placement error",
    "lack of inst:",
    "no inst:",
    "multiple identical inst",
    "inst not legal:",
    "is not completely inside",
    "overlaps with",
    "cross die net no terminal",
    "multiple terminals of one net",
    "Not legal",
    "Violated max utilization",
    "Detected spacing violation",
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


def _case_rules(case_input):
    """Read immutable die bounds, instance names and net names from the case input."""
    die = None
    inst_count = net_count = None
    insts = set()
    nets = set()
    with open(case_input, "rb") as handle:
        for raw in handle:
            line = raw.lstrip()
            if line.startswith((b"DieSize ", b"DieSize\t")):
                die = tuple(map(int, line.split()[1:]))
            elif line.startswith((b"NumInstances ", b"NumInstances\t")):
                inst_count = int(line.split()[1])
            elif line.startswith((b"Inst ", b"Inst\t")):
                insts.add(line.split()[1])
            elif line.startswith((b"NumNets ", b"NumNets\t")):
                net_count = int(line.split()[1])
            elif line.startswith((b"Net ", b"Net\t")):
                nets.add(line.split()[1])
    if (
        die is None
        or len(die) != 4
        or die[0] >= die[2]
        or die[1] >= die[3]
        or inst_count != len(insts)
        or net_count != len(nets)
        or not insts
        or not nets
    ):
        raise ValueError("missing or inconsistent die, instance, or net declarations")
    return die, insts, nets


def _coordinate(token):
    digits = token.lstrip(b"+-").lstrip(b"0") or b"0"
    magnitude = int(digits)
    return -magnitude if token.startswith(b"-") else magnitude


def _placement_problem(handle, die, insts, nets):
    """Validate output structure that Problem B_evaluator_0719 can silently ignore."""
    llx, lly, urx, ury = die
    seen = []
    declared = {}
    counts = {}
    current = None
    has_bytes = False
    for number, line in enumerate(handle, 1):
        has_bytes = True
        fields = line.removeprefix(b"\xef\xbb\xbf").split() if number == 1 else line.split()
        if not fields:
            continue
        key = fields[0]
        if key in SECTIONS:
            if len(fields) != 2 or not COUNT.fullmatch(fields[1]):
                return f"line {number}: section header {key.decode()} requires a nonnegative integer count"
            seen.append(key)
            current = key
            declared[key] = _coordinate(fields[1])
            counts[key] = 0
        elif key == b"Inst":
            if current not in (b"TopDiePlacement", b"BottomDiePlacement"):
                return f"line {number}: Inst record outside die placement section"
            if len(fields) != 4:
                return f"line {number}: Inst record must have 4 fields (Inst <name> <x> <y>)"
            if fields[1] not in insts:
                return f"line {number}: unknown instance {fields[1].decode('latin-1', 'replace')}"
            if not all(INTEGER.fullmatch(v) for v in fields[2:4]):
                return f"line {number}: coordinates must be integers"
            try:
                x, y = map(_coordinate, fields[2:4])
            except ValueError:
                return f"line {number}: coordinates outside DieSize"
            if not (llx <= x <= urx and lly <= y <= ury):
                return f"line {number}: instance coordinate ({x}, {y}) outside DieSize"
            counts[current] += 1
        elif key == b"Terminal":
            if current != b"NumTerminals":
                return f"line {number}: Terminal record outside NumTerminals section"
            if len(fields) != 4:
                return f"line {number}: Terminal record must have 4 fields (Terminal <net> <x> <y>)"
            if fields[1] not in nets:
                return f"line {number}: terminal names a net absent from the input"
            if not all(INTEGER.fullmatch(v) for v in fields[2:4]):
                return f"line {number}: terminal coordinates must be integers"
            try:
                x, y = map(_coordinate, fields[2:4])
            except ValueError:
                return f"line {number}: terminal coordinates outside DieSize"
            if not (llx <= x <= urx and lly <= y <= ury):
                return f"line {number}: terminal coordinate ({x}, {y}) outside DieSize"
            counts[current] += 1
        else:
            return f"line {number}: unexpected record starting with {key.decode('latin-1', 'replace')}"

    if not has_bytes:
        return "output file is empty"
    missing = [name.decode() for name in SECTIONS if name not in seen]
    if missing:
        return f"output has no {', '.join(missing)} section"
    if tuple(seen) != SECTIONS:
        return "write TopDiePlacement, BottomDiePlacement and NumTerminals once each, in order"
    for section in SECTIONS:
        if counts[section] != declared[section]:
            return (
                f"{section.decode()} declares {declared[section]} records "
                f"but contains {counts[section]}"
            )
    return None


def _run_evaluator(case_input, output_path, budget):
    """Run evaluator against writable temporary copies (read-only files segfault it)."""
    with tempfile.TemporaryDirectory(prefix="iccad2022b-eval-") as folder:
        tmp_in = os.path.join(folder, "input.txt")
        tmp_out = os.path.join(folder, "placement.txt")
        shutil.copyfile(case_input, tmp_in)
        shutil.copyfile(output_path, tmp_out)
        os.chmod(tmp_in, 0o644)
        os.chmod(tmp_out, 0o644)
        try:
            proc = subprocess.run(
                [EVAL, tmp_in, tmp_out],
                cwd=folder,
                capture_output=True,
                text=True,
                errors="replace",
                timeout=budget,
            )
            return proc, False
        except subprocess.TimeoutExpired as exc:
            return exc, True


def _native_report(proc):
    """Parse evaluator stdout/stderr into (objective, refusal_reasons, stopped_reason, util)."""
    if proc.returncode < 0:
        return None, [], f"died with signal {-proc.returncode}", None
    if proc.returncode != 0:
        diag = (proc.stderr.strip() or proc.stdout.strip())[-200:]
        return None, [], f"exited with status {proc.returncode}: {diag}", None
    if proc.stderr.strip():
        return None, [], f"wrote a diagnostic to stderr: {proc.stderr.strip()[-200:]}", None

    totals = []
    reasons = []
    util = dict(top_die=None, bottom_die=None)
    for raw in proc.stdout.splitlines():
        line = raw.strip()
        if not line:
            continue
        m_util = UTIL.search(line)
        if m_util:
            key = "top_die" if m_util.group(1) == "TopDie" else "bottom_die"
            util[key] = dict(
                area=m_util.group(2),
                util=float(m_util.group(3)),
                max_util=float(m_util.group(4)),
            )
            continue
        if line.startswith(SCORE_PREFIX):
            m_score = SCORE.fullmatch(line)
            if m_score:
                val = float(m_score.group(1))
                if math.isfinite(val):
                    totals.append(int(val) if val.is_integer() else val)
                    continue
            return None, [], f"malformed score line: {line}", util
        if PROGRESS.fullmatch(line):
            continue
        if any(tok in line for tok in REFUSALS):
            reasons.append(line)
            continue
        if line == "input error":
            return None, [], "evaluator reported bare `input error`", util
        if "BBox" in line or "term:" in line:
            # Diagnostic detail accompanying a spacing/overlap/out-of-die refusal
            reasons.append(line)
            continue

    if reasons:
        return None, reasons, None, util
    if len(totals) == 1:
        return totals[0], [], None, util
    tail = proc.stdout.strip()[-300:].replace("\n", " ")
    return None, [], f"gave no verdict: {tail or 'no output'}", util


def _control(case_input):
    """Run evaluator on the minimal empty-section control to test harness soundness."""
    with tempfile.TemporaryDirectory(prefix="iccad2022b-control-") as folder:
        ctrl_out = os.path.join(folder, "control.txt")
        with open(ctrl_out, "wb") as handle:
            handle.write(CONTROL)
        try:
            proc, timed_out = _run_evaluator(case_input, ctrl_out, CONTROL_S)
        except OSError as exc:
            return "error", f"could not start evaluator: {exc}"
    if timed_out:
        return "timeout", f"did not finish within {CONTROL_S} s"
    _, reasons, stopped, _ = _native_report(proc)
    if reasons and not stopped:
        return "verdict", "; ".join(reasons[:2])
    return "error", stopped or "gave no verdict on control"


def _resolve_input(case):
    raw = case.get("input")
    if raw and os.path.isabs(raw):
        return raw
    base_name = case.get("basename") or (case["id"] + ".txt" if case.get("id") else None)
    if base_name:
        return os.path.join(BASE, base_name)
    return os.path.join(ROOT, raw) if raw else None


def score(case, output_dir, spec):
    case_input = _resolve_input(case)
    if not case_input or not os.path.isfile(case_input):
        return _err("JUDGE_ERROR", f"case input missing: {case_input}")
    if not os.path.isfile(EVAL) or not os.access(EVAL, os.X_OK):
        return _err("JUDGE_ERROR", f"evaluator missing or not executable: {EVAL}")
    try:
        die, insts, nets = _case_rules(case_input)
    except (OSError, ValueError, IndexError) as exc:
        return _err("JUDGE_ERROR", f"could not parse case input: {exc}")

    entry = spec["run"]["entry_output"]
    out_path = os.path.join(output_dir, entry)
    try:
        info = os.lstat(out_path)
    except FileNotFoundError:
        return _err("NO_OUTPUT", f"submission wrote no {entry}")
    except PermissionError as exc:
        return _invalid(f"cannot inspect {entry}: {exc}")
    except OSError as exc:
        return _err("JUDGE_ERROR", f"cannot inspect {entry}: {exc}")

    if stat.S_ISDIR(info.st_mode):
        return _invalid(f"{entry} is a directory")
    if not stat.S_ISREG(info.st_mode):
        return _invalid(f"{entry} is not a regular file")
    if info.st_size == 0:
        return _invalid(f"{entry} is empty")

    try:
        with open(out_path, "rb") as handle:
            problem = _placement_problem(handle, die, insts, nets)
    except PermissionError as exc:
        return _invalid(f"cannot read {entry}: {exc}")
    except OSError as exc:
        return _err("JUDGE_ERROR", f"I/O error reading {entry}: {exc}")

    if problem is not None:
        return _invalid({"kind": "output_format", "reason": problem})

    budget = case.get("judge_time_s", spec.get("limits", {}).get("judge_time_s"))
    try:
        proc, timed_out = _run_evaluator(case_input, out_path, budget)
    except OSError as exc:
        return _err("JUDGE_ERROR", f"could not start evaluator: {exc}")

    if timed_out:
        failure = f"did not finish within {budget:g} s"
        outcome, said = _control(case_input)
        if outcome != "verdict":
            return _err(
                "JUDGE_TIMEOUT" if outcome == "timeout" else "JUDGE_ERROR",
                f"evaluator {failure}; control {said}",
            )
        return _invalid({"kind": "evaluator_timeout", "reason": failure, "control": said})

    objective, reasons, stopped, util = _native_report(proc)
    if reasons and not stopped:
        return _invalid({"kind": "rejected", "reasons": reasons[:8], "n_reasons": len(reasons)})
    if objective is not None and not stopped:
        return dict(
            status="VALID",
            objective=objective,
            legal=True,
            spec_constraint_valid=True,
            detail=dict(total_hpwl=objective, utilization=util),
        )

    outcome, said = _control(case_input)
    if outcome != "verdict":
        return _err(
            "JUDGE_TIMEOUT" if outcome == "timeout" else "JUDGE_ERROR",
            f"evaluator {stopped}; control {said}",
        )
    return _invalid(
        {
            "kind": "evaluator_stopped",
            "reason": stopped,
            "exit_status": proc.returncode,
            "control": said,
        }
    )
