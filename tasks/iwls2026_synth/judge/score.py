"""Run judge.py for a case and assemble its accepted area/depth frontier.

The time of the evaluation is the organiser's alone. Their scoring script runs
with `--timeout 60`: one equivalence check of a file has 60 seconds, and a file
whose check times out or stays undecided is moved away and is not scored. That
is a limit of the organiser's and it is kept (`FILE_TIME_S`). For the case as a
whole the organiser states none, so the judge sets none: every file gets its
own check, however many files there are and however long the case has run. A
deadline of 700 s for the case, and a limit of 600 s where the organiser wrote
60, were the benchmark's own.
"""
import argparse
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
import stat
import subprocess
import sys
import tempfile

JUDGE_SOURCE = Path(__file__).with_name("judge.py")
JUDGE_PY = str(JUDGE_SOURCE)
# The organiser's limit on one equivalence check (`--timeout 60` of their scoring script): a hard limit. A file
# whose check does not finish in it is not scored, as in their script.
FILE_TIME_S = 60
CONTROL_TIME_S = 4


def error(status, detail):
    return dict(status=status, objective=None, legal=None,
                spec_constraint_valid=None, detail=detail)


def _pareto(points):
    """Non-dominated (level, area) points sorted by level, then area."""
    front = []
    best_area = float("inf")
    for level, area in sorted(points):
        if area < best_area:
            front.append((level, area))
            best_area = area
    return front


def _judge(path, truth, design, result, budget):
    """Return the judge's record or a pair describing why it could not decide."""
    cmd = [sys.executable, "-IB", JUDGE_PY, "--truth", str(truth), "--aig", str(path),
           "--result", str(result), "--design", design]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=budget)
    except subprocess.TimeoutExpired:
        return "timeout", f"did not finish within its {budget:.4g} s"
    except OSError as exc:
        return "infrastructure", f"could not start the judge: {exc}"
    if proc.returncode:
        tail = (proc.stdout + proc.stderr).strip()[-400:]
        return "no verdict", f"ended without a verdict (exit status {proc.returncode}): {tail}"
    try:
        with open(result, encoding="utf-8") as stream:
            record = json.load(stream)
    except (OSError, ValueError) as exc:
        return "no verdict", (f"ended without a verdict (exit status {proc.returncode}): "
                              f"its answer could not be read ({type(exc).__name__}: {exc})")
    if isinstance(record, dict):
        verdict = record.get("verdict")
        if verdict == "ACCEPTED" and all(type(record.get(key)) is int and record[key] >= 0
                                        for key in ("depth", "area")):
            return record
        if verdict == "REJECTED":
            return record
        if verdict == "JUDGE_ERROR" and record.get("phase") == "input":
            return "infrastructure", record.get("reason") or "cannot read truth table"
    reason = record.get("reason", "unexpected verdict") if isinstance(record, dict) else "unexpected verdict"
    return "undecided", f"answered that it could not decide: {reason}"


def _control(truth, design):
    """Ask the judge for a verdict on a zero-gate AIG with this case's ports."""
    try:
        lines = [line for line in Path(truth).read_text().split("\n") if line]
        n_out, width = len(lines), len(lines[0])
        n_in = width.bit_length() - 1
    except (OSError, ValueError, IndexError) as exc:
        return "no verdict", f"could not read the truth table to run: {exc}"
    with tempfile.TemporaryDirectory(prefix="iwls2026-control-") as folder:
        path = Path(folder) / "case_000.aig"
        path.write_text(f"aig {n_in} {n_in} 0 {n_out} 0\n" + "0\n" * n_out, encoding="ascii")
        return _judge(path, truth, design, Path(folder) / "result.json", CONTROL_TIME_S)


def input_error(truth, design):
    """Check trusted inputs before deciding anything about the solver's output."""
    try:
        if not Path(JUDGE_PY).is_file():
            return error("JUDGE_ERROR", "judge.py is unavailable")
        source = spec_from_file_location("iwls2026_input_reader", JUDGE_SOURCE)
        judge = module_from_spec(source)
        source.loader.exec_module(judge)
    except (OSError, SyntaxError) as exc:
        return error("JUDGE_ERROR", f"could not load judge.py: {exc}")

    try:
        if not Path(truth).is_file():
            return error("JUDGE_ERROR", f"truth table not staged: {design}")
        judge.read_truth_rows(truth)
    except (OSError, ValueError, MemoryError) as exc:
        return error("JUDGE_ERROR", f"cannot read truth table: {exc}")
    return None


def _feedback_delivery_error(mapped):
    """Apply the sealed runner's output delivery rules to local feedback."""
    try:
        mapped.lstat()
    except FileNotFoundError:
        return error("NO_OUTPUT", f"declared entry output not produced: {mapped.name}")
    except PermissionError:
        pass  # reported with the same reason as other unreadable directories below

    pending = [mapped]
    files = []
    prefix = "declared entry output cannot be delivered: "
    try:
        while pending:
            path = pending.pop()
            mode = path.lstat().st_mode
            if stat.S_ISDIR(mode):
                pending.extend(path.iterdir())
            elif stat.S_ISREG(mode):
                files.append(path)
            else:
                return error("INVALID", prefix + f"{path.relative_to(mapped.parent)} is not a regular file")
    except PermissionError as exc:
        return error("INVALID", prefix + f"cannot read {path.relative_to(mapped.parent)}: {exc.strerror or exc}")

    try:
        for path in files:
            with path.open("rb"):
                pass
    except PermissionError as exc:
        return error("INVALID", f"cannot read {mapped.name}: {exc.strerror or exc}")
    return None


def score_directory(truth, design, sub_dir, *, file_budget=FILE_TIME_S, check_delivery=False):
    """Score the declared output directory using the supplied case's truth table.

    `file_budget` is the organiser's limit on one file's check, in seconds; the default is their 60.
    """
    problem = input_error(truth, design)
    if problem is not None:
        return problem
    sub_dir = Path(sub_dir)
    if check_delivery:
        problem = _feedback_delivery_error(sub_dir)
        if problem is not None:
            return problem
    try:
        info = sub_dir.lstat()
    except FileNotFoundError:
        return error("NO_OUTPUT", f"submission wrote no {sub_dir.name}/ directory")
    except PermissionError as exc:
        return error("INVALID", f"cannot read {sub_dir.name}/: {exc.strerror or exc}")
    except OSError as exc:
        return error("JUDGE_ERROR", f"cannot inspect {sub_dir.name}/: {exc}")
    if not stat.S_ISDIR(info.st_mode):
        if stat.S_ISREG(info.st_mode):
            return error("NO_OUTPUT", f"submission wrote no {sub_dir.name}/ directory")
        return error("INVALID", f"{sub_dir.name} is not a regular directory; the judge reads the AIG files of a "
                                f"directory named {sub_dir.name}/, and refuses a link or a special file there as the "
                                f"sealed runner refuses a file that is not a regular file")
    aigs = sorted(sub_dir.glob("*.aig"))
    aigs = [path for path in aigs if not path.name.startswith(".")]
    if not aigs:
        return error("INVALID", f"{sub_dir.name}/ contains no .aig files")
    with tempfile.TemporaryDirectory(prefix="iwls2026-judge-") as folder:
        return _score_files(aigs, truth, design, file_budget, Path(folder))


def _regular_answer(path):
    """Whether an answer the judge has listed is a regular file: `False` for a link, a directory or a file gone since.

    A fault of the filesystem (an `EIO`, an `ESTALE`) is raised: it is the judge's, not the submission's.
    """
    try:
        return stat.S_ISREG(path.lstat().st_mode)
    except FileNotFoundError:
        return False


def _score_files(aigs, truth, design, file_budget, answers):
    """Judge the files one by one, each within the organiser's `file_budget`; no deadline of the judge's own ends
    the case."""
    accepted, rejected = [], []
    for path in aigs:
        name = path.name
        try:
            regular = _regular_answer(path)
        except OSError as exc:
            return error("JUDGE_ERROR", f"could not inspect the answer {name}: {exc}")
        if not regular:
            rejected.append(dict(file=name, reason="expected a regular AIG file"))
            continue
        outcome = _judge(path, truth, design, answers / (name + ".json"), file_budget)
        if not isinstance(outcome, dict):
            kind, why = outcome
            if kind == "infrastructure":
                return error("JUDGE_ERROR", why)
            control = _control(truth, design)
            if not isinstance(control, dict):
                return error("JUDGE_TIMEOUT" if control[0] == "timeout" else "JUDGE_ERROR",
                             f"judge {why} for {name}; the same judge on a zero-gate AIG for this case {control[1]}")
            # The organiser's rule for a file whose check timed out or stayed undecided: it is not scored (their
            # script moves it to `buggy/`). The case goes on with its other files.
            rejected.append(dict(file=name, reason=f"the judge {why} on this file; the same judge on a "
                                                    "zero-gate AIG for this case gives its verdict"))
        elif outcome["verdict"] == "ACCEPTED":
            accepted.append((outcome["depth"], outcome["area"], name))
        else:
            rejected.append(dict(file=name, reason=outcome.get("reason")))

    if not accepted:
        return dict(status="INVALID", objective=None, legal=False, spec_constraint_valid=False,
                    detail=dict(kind="no_accepted_aig", rejected=rejected))
    front = _pareto({(depth, area) for depth, area, _ in accepted})
    detail = dict(
        kind="accepted",
        official_metrics=dict(
            accepted_aigs=len(accepted),
            rejected_aigs=len(rejected),
            pareto_points=len(front),
            min_area=min(area for _, area in front),
            min_depth=front[0][0],
            counted_after_structural_hashing=True,
        ),
        points=dict(
            accepted_points=[dict(level=d, area=a, file=f) for d, a, f in accepted],
            pareto_frontier=[dict(level=d, area=a) for d, a in front],
        ),
        rejected=rejected,
    )
    return dict(status="VALID", objective=None, legal=True, spec_constraint_valid=True, detail=detail)


def print_feedback(result):
    status, detail = result["status"], result["detail"]
    print(status)
    if isinstance(detail, str):
        print(f"  {detail}")
    else:
        for point in detail.get("points", {}).get("accepted_points", []):
            print(f"  {point['file']}: ACCEPTED  area={point['area']} depth={point['level']}")
        for file in detail.get("rejected", []):
            print(f"  {file['file']}: REJECTED  {file['reason']}")
        if status == "VALID":
            print("  Pareto frontier (depth, area):")
            for point in detail["points"]["pareto_frontier"]:
                print(f"    {point['level']}, {point['area']}")
        elif "reason" in detail:
            print(f"  {detail['reason']}")
    if status == "VALID":
        return 0
    if status in ("NO_OUTPUT", "INVALID"):
        return 1
    return 2


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--truth", required=True, type=Path)
    parser.add_argument("--design", required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--mapped", type=Path)
    mode.add_argument("--check-input", action="store_true")
    args = parser.parse_args()
    if args.check_input:
        problem = input_error(args.truth, args.design)
        return print_feedback(problem) if problem is not None else 0
    return print_feedback(score_directory(args.truth, args.design, args.mapped, check_delivery=True))


if __name__ == "__main__":
    sys.exit(main())
