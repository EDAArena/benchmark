"""Run judge.py for a single IWLS 2024 XAIG AIG submission and return the verdict."""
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
FILE_TIME_S = 60
CONTROL_TIME_S = 4


def error(status, detail):
    return dict(status=status, objective=None, legal=None,
                spec_constraint_valid=None, detail=detail)


def invalid(detail):
    return dict(status="INVALID", objective=None, legal=False,
                spec_constraint_valid=False, detail=detail)


def _judge(path, truth, result, budget):
    cmd = [sys.executable, "-IB", JUDGE_PY, "--truth", str(truth),
           "--aig", str(path), "--result", str(result)]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=budget)
    except subprocess.TimeoutExpired:
        return "timeout", f"did not finish within its {budget:.4g} s"
    except OSError as exc:
        return "infrastructure", f"could not start judge.py: {exc}"
    if proc.returncode:
        tail = (proc.stdout + proc.stderr).strip()[-400:]
        return "no verdict", f"ended without a verdict (exit status {proc.returncode}): {tail}"
    try:
        with open(result, encoding="utf-8") as stream:
            record = json.load(stream)
    except (OSError, ValueError) as exc:
        return "no verdict", f"answer unreadable ({type(exc).__name__}: {exc})"
    if isinstance(record, dict):
        verdict = record.get("verdict")
        if verdict == "ACCEPTED" and all(type(record.get(k)) is int and record[k] >= 0
                                         for k in ("area", "depth")):
            return record
        if verdict == "REJECTED":
            return record
        if verdict == "JUDGE_ERROR" and record.get("phase") in ("input", "cost"):
            return "infrastructure", record.get("reason") or "cannot read truth table"
    reason = record.get("reason", "unexpected verdict") if isinstance(record, dict) else "unexpected verdict"
    return "undecided", f"could not decide: {reason}"


def _control(truth):
    try:
        lines = [line for line in Path(truth).read_text().split("\n") if line]
        n_out, width = len(lines), len(lines[0])
        n_in = width.bit_length() - 1
    except (OSError, ValueError, IndexError) as exc:
        return "no verdict", f"could not read truth table for control: {exc}"
    with tempfile.TemporaryDirectory(prefix="iwls2024_xaig-control-") as folder:
        path = Path(folder) / "control.aig"
        path.write_text(f"aig {n_in} {n_in} 0 {n_out} 0\n" + "0\n" * n_out, encoding="ascii")
        return _judge(path, truth, Path(folder) / "result.json", CONTROL_TIME_S)


def input_error(truth, design):
    try:
        if not Path(JUDGE_PY).is_file():
            return error("JUDGE_ERROR", "judge.py is unavailable")
        source = spec_from_file_location("iwls2024_xaig_input_reader", JUDGE_SOURCE)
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


def score_file(truth, design, aig_path, *, file_budget=FILE_TIME_S):
    problem = input_error(truth, design)
    if problem is not None:
        return problem
    aig_path = Path(aig_path)
    try:
        info = aig_path.lstat()
    except FileNotFoundError:
        return error("NO_OUTPUT", f"submission wrote no {aig_path.name}")
    except PermissionError as exc:
        return invalid(f"cannot read {aig_path.name}: {exc.strerror or exc}")
    except OSError as exc:
        return error("JUDGE_ERROR", f"cannot inspect {aig_path.name}: {exc}")

    if stat.S_ISDIR(info.st_mode):
        return invalid(f"{aig_path.name} is a directory, not a regular file")
    if not stat.S_ISREG(info.st_mode):
        return invalid(f"{aig_path.name} is not a regular file")
    if info.st_size == 0:
        return invalid(f"{aig_path.name} is empty")
    try:
        with aig_path.open("rb"):
            pass
    except PermissionError as exc:
        return invalid(f"cannot read {aig_path.name}: {exc.strerror or exc}")
    except OSError as exc:
        return error("JUDGE_ERROR", f"cannot read {aig_path.name}: {exc}")

    with tempfile.TemporaryDirectory(prefix="iwls2024_xaig-judge-") as folder:
        outcome = _judge(aig_path, truth, Path(folder) / "result.json", file_budget)
        if not isinstance(outcome, dict):
            kind, why = outcome
            if kind == "infrastructure":
                return error("JUDGE_ERROR", why)
            control = _control(truth)
            if not isinstance(control, dict):
                return error(
                    "JUDGE_TIMEOUT" if control[0] == "timeout" else "JUDGE_ERROR",
                    f"judge {why}; the same judge on a zero-gate AIG for this case {control[1]}",
                )
            return invalid(dict(
                kind="judge_stopped",
                reason=f"judge {why}; the same judge on a zero-gate AIG gave a verdict",
            ))
        if outcome["verdict"] == "ACCEPTED":
            area = outcome["area"]
            return dict(
                status="VALID",
                objective=area,
                legal=True,
                spec_constraint_valid=True,
                detail=dict(
                    xaig_nodes=area,
                    xor_gates=outcome.get('xor_gates', 0),
                    and_gates=outcome.get('and_gates', area),
                    depth=outcome["depth"],
                    raw_and_gates=outcome.get("raw_and_gates", area),
                    patterns_checked=outcome["patterns_checked"],
                    outputs_proved=outcome["outputs_proved"],
                    counted_after_structural_hashing=True,
                ),
            )
        return invalid(dict(
            kind="rejected",
            reason=outcome.get("reason", "rejected"),
            failing_outputs=outcome.get("failing_outputs"),
            differing_patterns=outcome.get("differing_patterns"),
        ))


def print_feedback(result):
    status, detail = result["status"], result["detail"]
    print(status)
    if isinstance(detail, str):
        print(f"  {detail}")
    elif status == "VALID":
        print(f"  ACCEPTED  xaig_nodes={detail['xaig_nodes']} depth={detail['depth']} "
              f"(checked {detail['patterns_checked']} patterns, {detail['outputs_proved']} outputs)")
    else:
        print(f"  REJECTED  {detail.get('reason', detail)}")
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
    mode.add_argument("--aig", type=Path)
    mode.add_argument("--check-input", action="store_true")
    args = parser.parse_args()
    if args.check_input:
        problem = input_error(args.truth, args.design)
        return print_feedback(problem) if problem is not None else 0
    return print_feedback(score_file(args.truth, args.design, args.aig))


if __name__ == "__main__":
    sys.exit(main())
