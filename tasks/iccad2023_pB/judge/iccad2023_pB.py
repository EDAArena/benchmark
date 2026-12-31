"""Score ICCAD 2023 Problem B with the pinned evaluator."""

import math
import os
import re
import shutil
import stat
import subprocess
import tempfile

ROOT = "/opt/eda-benchmark/evidence"
EVAL = os.path.join(ROOT, "work/bench/iccad2023_pB/ProblemB_evaluator_20230418")

SECTIONS = (b"TopDiePlacement", b"BottomDiePlacement", b"NumTerminals")
INTEGER = re.compile(rb"[+-]?[0-9]+")
COUNT = re.compile(rb"(?:\+?[0-9]+|-0+)")

# On every frozen case this complete, empty placement gets "lack of inst".
CONTROL = b"".join(name + b" 0\n" for name in SECTIONS)
CONTROL_S = 300
SCORE_PREFIX = "Total score for this design is"
SCORE = re.compile(r"Total score for this design is[ \t]+([-+]?[0-9]+(?:\.[0-9]+)?)")
UTIL = re.compile(r"\[(TopDie|BottomDie)\]\s*Area\(used/max\):\s*(\d+/\d+)\s*"
                  r"Util:\s*(\d+(?:\.\d+)?)\s*Max Util:\s*(\d+(?:\.\d+)?)")
PROGRESS = re.compile(r"=+|Check .*|Done|Start to check.*|Summery|Summary|\[(TopDie|BottomDie)\]")
# A bare "input error" can refer to either argument. It needs a control.
REFUSALS = ("error input: parse Inst placement result", "error input: parse Terminal",
            "error input: inst placement error", "lack of inst:", "no inst:",
            "multiple identical inst", "illegal orientation of inst:", "cell is rotated",
            "cell is not on the row:", "cross die net no terminal", "multiple terminals of one net",
            "Not legal", "Violated max utilization", "Detected spacing violation")


def _case_rules(case_input):
    """Read the die and net names from the immutable case data."""
    die = count = None
    nets = set()
    with open(case_input, "rb") as handle:
        for raw in handle:
            line = raw.lstrip()
            if line.startswith((b"DieSize ", b"DieSize\t")):
                die = tuple(map(int, line.split()[1:]))
            elif line.startswith((b"NumNets ", b"NumNets\t")):
                count = int(line.split()[1])
            elif line.startswith((b"Net ", b"Net\t")):
                nets.add(line.split()[1])
    if die is None or len(die) != 4 or die[0] >= die[2] or die[1] >= die[3] or count != len(nets):
        raise ValueError("missing or inconsistent die or net declarations")
    return die, nets


def _coordinate(token):
    digits = token.lstrip(b"+-").lstrip(b"0") or b"0"
    magnitude = int(digits)
    return -magnitude if token.startswith(b"-") else magnitude


def _placement_problem(handle, die, nets):
    """Check the parts of the output grammar the evaluator can ignore.

    It can score incomplete or repeated sections, truncate a number or ignore
    extra fields, and accept a nonexistent net or an anchor far outside the die.
    Record counts, instance and orientation legality, complete outlines, row
    placement, overlap, utilisation and terminal spacing are its decisions.
    """
    llx, lly, urx, ury = die
    seen = []
    has_bytes = False
    for number, line in enumerate(handle, 1):
        has_bytes = True
        # Let the evaluator diagnose a BOM in its input.
        fields = line.removeprefix(b"\xef\xbb\xbf").split() if number == 1 else line.split()
        if not fields:
            continue
        key = fields[0]
        if key in SECTIONS:
            if len(fields) != 2 or not COUNT.fullmatch(fields[1]):
                return f"line {number}: a section header requires a nonnegative integer count"
            seen.append(key)
        elif key in (b"Inst", b"Terminal"):
            if len(fields) != (5 if key == b"Inst" else 4):
                return f"line {number}: wrong number of fields in {key.decode()} record"
            if not all(INTEGER.fullmatch(value) for value in fields[2:4]):
                return f"line {number}: coordinates must be integers"
            try:
                x, y = map(_coordinate, fields[2:4])
            except ValueError:
                return f"line {number}: coordinates outside DieSize"
            if not (llx <= x <= urx and lly <= y <= ury):
                return f"line {number}: coordinates outside DieSize"
            if key == b"Terminal" and fields[1] not in nets:
                return f"line {number}: terminal names a net absent from the input"
        # Other tokens are left for the evaluator to diagnose.
    if not has_bytes:
        return "output file is empty"
    missing = [name.decode() for name in SECTIONS if name not in seen]
    if missing:
        return f"output has no {', '.join(missing)} section"
    if tuple(seen) != SECTIONS:
        return "write each placement section once, in the specified order"
    return None


def _native_report(proc):
    """Return (objective, refusal, stopped reason, utilisation)."""
    if proc.returncode < 0:
        return None, [], f"died with signal {-proc.returncode}", None
    if proc.returncode:
        diagnostic = (proc.stderr.strip() or proc.stdout.strip())[-200:]
        return None, [], f"exited with status {proc.returncode}: {diagnostic}", None
    if proc.stderr.strip():
        return None, [], f"wrote a diagnostic: {proc.stderr.strip()[-200:]}", None

    totals = []
    reasons = []
    util = dict(top_die=None, bottom_die=None)
    for raw in proc.stdout.splitlines():
        line = raw.strip()
        if not line or PROGRESS.fullmatch(line):
            continue
        used = UTIL.fullmatch(line)
        if used:
            die, area, use, max_use = used.groups()
            util["top_die" if die == "TopDie" else "bottom_die"] = dict(
                area=area, util=float(use), max_util=float(max_use))
        elif line.startswith(SCORE_PREFIX):
            score = SCORE.fullmatch(line)
            totals.append(float(score[1]) if score else math.nan)
        else:
            reasons.append(line)
    if len(totals) == 1 and math.isfinite(totals[0]) and totals[0] >= 0 and not reasons:
        return totals[0], [], None, util
    if not totals and any(line == "no inst" or line.startswith(REFUSALS) for line in reasons):
        return None, reasons, None, None
    detail = "; ".join(reasons[:2])
    what = "reported an ambiguous score" if totals else "ended without a verdict"
    return None, [], f"{what}: {detail}" if detail else what, None


def _evaluate(case_input, output, budget):
    return subprocess.run([EVAL, case_input, output], capture_output=True, text=True,
                          errors="replace", timeout=budget)


def _control(case_input, budget=CONTROL_S):
    """Check that the same evaluator can finish on its own control file."""
    try:
        with tempfile.TemporaryDirectory(prefix="iccad2023pb-control-") as folder:
            path = os.path.join(folder, "placement.txt")
            with open(path, "wb") as handle:
                handle.write(CONTROL)
            objective, refusal, what, _ = _native_report(_evaluate(case_input, path, budget))
    except subprocess.TimeoutExpired:
        return False, f"did not finish within its {budget:g} s"
    except OSError as exc:
        return False, f"could not run the control: {exc}"
    if what:
        return False, what
    if len(refusal) == 1 and refusal[0].startswith("lack of inst:"):
        return True, refusal[0][:200]
    reported = " ".join(refusal[:2]) if refusal else f"{SCORE_PREFIX} {objective:g}"
    return False, f"did not give the expected control verdict: {reported[:200]}"


def _stopped(case_input, what):
    gave, control = _control(case_input)
    if gave:
        return _invalid(f"the evaluator {what} on this output; the same evaluator on the three "
                        f"section headers with count 0 answered: {control}")
    return _err("JUDGE_TIMEOUT" if control.startswith("did not finish") else "JUDGE_ERROR",
                f"evaluator {what} on the output; the same evaluator on the control output {control}")


def _err(status, detail):
    return dict(status=status, objective=None, legal=None, spec_constraint_valid=None, detail=detail)


def _invalid(detail):
    return dict(status="INVALID", objective=None, legal=False, spec_constraint_valid=False, detail=detail)


def _shape_fault(mode):
    if stat.S_ISDIR(mode):
        return "is a directory"
    if not stat.S_ISREG(mode):
        return "is not a regular file"
    return None


def output_shape_fault(path):
    """The entry path must refer to a regular file when it exists."""
    try:
        return _shape_fault(os.lstat(path).st_mode)
    except OSError:
        return "is not a regular file"


def score(case, output_dir, spec):
    entry = spec["run"]["entry_output"]
    case_input = case.get("input")
    if not case_input or not os.path.isfile(case_input):
        return _err("JUDGE_ERROR", f"case input missing: {case_input}")
    try:
        die, nets = _case_rules(case_input)
    except (OSError, ValueError, IndexError) as exc:
        return _err("JUDGE_ERROR", f"cannot read case declarations: {exc}")
    if not os.path.isfile(EVAL) or not os.access(EVAL, os.X_OK):
        return _err("JUDGE_ERROR", f"evaluator missing or not executable: {EVAL}")

    out = os.path.join(output_dir, entry)
    try:
        fault = _shape_fault(os.lstat(out).st_mode)
    except FileNotFoundError:
        return _err("NO_OUTPUT", f"submission wrote no {entry}")
    except PermissionError:
        return _invalid(f"cannot read {entry}: Permission denied")
    except OSError as exc:
        return _err("JUDGE_ERROR", f"cannot inspect output: {exc}")
    if fault:
        return _invalid(f"the output path {out} {fault}; the judge reads one regular file named {entry}")
    try:
        source = open(out, "rb")
    except PermissionError:
        return _invalid(f"cannot read {entry}: Permission denied")
    except OSError as exc:
        return _err("JUDGE_ERROR", f"cannot read output: {exc}")

    # The native evaluator opens both arguments read-write. It reports 0 if
    # that open fails on the result. As for the case input, give it a private
    # writable file containing the original bytes.
    budget = case.get("judge_time_s", spec.get("limits", {}).get("judge_time_s"))
    try:
        with source, tempfile.TemporaryDirectory(prefix="iccad2023pb-output-") as folder:
            snapshot = os.path.join(folder, entry)
            with open(snapshot, "wb") as handle:
                shutil.copyfileobj(source, handle)
            with open(snapshot, "rb") as handle:
                problem = _placement_problem(handle, die, nets)
            if problem:
                return _invalid(problem)
            objective, refusal, what, util = _native_report(_evaluate(case_input, snapshot, budget))
    except subprocess.TimeoutExpired:
        return _stopped(case_input, f"did not finish within {budget:g} s")
    except OSError as exc:
        return _err("JUDGE_ERROR", f"cannot prepare or run the evaluator: {exc}")
    if what:
        return _stopped(case_input, what)
    if refusal:
        return dict(status="INVALID", objective=None, legal=False, spec_constraint_valid=None, detail=refusal[:5])
    return dict(status="VALID", objective=objective, legal=True, spec_constraint_valid=True, detail=util)
