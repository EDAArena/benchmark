"""Run judge.py and turn its result into the task's per-case verdict.

The contest sets no timeout for this judge. Wait for its verdict.
"""

import argparse
from dataclasses import dataclass
import importlib.util
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile


JUDGE_PY = str(Path(__file__).resolve().with_name("judge.py"))


def _err(status, detail):
    refused = status == "INVALID"
    return dict(status=status, objective=None, objectives=None,
                legal=False if refused else None,
                spec_constraint_valid=False if refused else None,
                detail=detail)


def _netlist_primary_inputs(path):
    """Get the PI order used to build the control, using the evaluator's reader."""
    core = Path(JUDGE_PY).with_name("judge_core.py")
    spec = importlib.util.spec_from_file_location("atpg_judge_core_for_pi_order", core)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return list(module.parse_cell_netlist(Path(path).read_text()).inputs)


@dataclass(frozen=True)
class Evaluation:
    read_started: bool
    record: object = None
    detail: str = ""
    timed_out: bool = False


def _judge(netlist, vectors_path, budget):
    """Run the judge on one pattern file: `budget` is its time in seconds, or None for no limit."""
    with tempfile.TemporaryDirectory(prefix="atpg-judge-") as folder:
        result = Path(folder) / "result.json"
        marker = Path(folder) / "output-read"
        cmd = [sys.executable, "-IB", JUDGE_PY, "--netlist", netlist,
               "--vectors", str(vectors_path), "--result", str(result),
               "--output-read-marker", str(marker)]
        try:
            process = subprocess.run(cmd, capture_output=True, text=True,
                                     errors="replace", timeout=budget)
        except subprocess.TimeoutExpired:
            return Evaluation(marker.is_file(), timed_out=True,
                              detail=f"did not finish within its {budget:g} s")
        except OSError as e:
            return Evaluation(False, detail=f"could not start: {e}")
        read_started = marker.is_file()
        if process.returncode or not result.is_file() or result.stat().st_size == 0:
            tail = ((process.stdout or "") + (process.stderr or "")).strip()[-400:]
            if process.returncode == os.EX_IOERR:
                raise OSError(tail or "judge could not write its verdict")
            detail = f"ended without a verdict (exit status {process.returncode})"
            return Evaluation(read_started, detail=f"{detail}: {tail}" if tail else detail)
        try:
            return Evaluation(read_started, record=json.loads(result.read_text()))
        except ValueError as e:
            return Evaluation(read_started, detail=f"could not read the verdict: {e}")


def _accepted(record):
    if not isinstance(record, dict) or record.get("verdict") != "ACCEPTED":
        return False
    total = record.get("faults_total")
    detected = record.get("detected")
    vectors = record.get("vectors")
    fc = record.get("fc")
    return (type(total) is int and total > 0
            and type(detected) is int and 0 <= detected <= total
            and type(vectors) is int and vectors > 0
            and type(fc) in (int, float) and 0 <= fc <= 1)


def _problem(evaluation):
    record = evaluation.record
    if evaluation.detail:
        return evaluation.detail
    if isinstance(record, dict):
        return f"{record.get('verdict')}: {record.get('reason', 'unusable verdict')}"
    return "returned no usable verdict"


def _control(netlist, budget):
    inputs = _netlist_primary_inputs(netlist)
    with tempfile.TemporaryDirectory(prefix="atpg-control-") as folder:
        path = Path(folder) / "patterns.txt"
        path.write_text("pi_list " + " ".join(inputs) + "\n" + "0" * len(inputs) + "\n", encoding="utf-8")
        return _judge(netlist, path, budget)


def _directory_delivery_problem(entry):
    """Check whether sealed delivery could hash a directory at the file's path."""
    pending = [entry]
    while pending:
        path = pending.pop()
        try:
            mode = path.lstat().st_mode
            if stat.S_ISDIR(mode):
                pending.extend(path.iterdir())
            elif stat.S_ISREG(mode):
                with path.open("rb"):
                    pass
            else:
                return f"{path.relative_to(entry.parent)} is not a regular file"
        except PermissionError as e:
            return f"cannot read {path.relative_to(entry.parent)}: {e.strerror or e}"
    return None


def score(case, output_dir, spec):
    netlist = case.get("netlist") or case.get("input")
    if not netlist or not Path(netlist).is_file():
        return _err("JUDGE_ERROR", f"netlist not staged: {netlist}")
    if not Path(JUDGE_PY).is_file():
        return _err("JUDGE_ERROR", "judge.py is missing")

    entry = (spec.get("run") or {}).get("entry_output") or "patterns.txt"
    path = Path(output_dir) / entry
    missing = f"submission wrote no {entry}"
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return _err("NO_OUTPUT", missing)
    except PermissionError as e:
        return _err("INVALID", f"cannot access the submission's {entry}: {e}")
    if stat.S_ISDIR(mode):
        try:
            problem = _directory_delivery_problem(path)
        except OSError as e:
            return _err("JUDGE_ERROR", f"could not inspect {entry}: {e}")
        if problem:
            return _err("INVALID", f"declared entry output cannot be delivered: {problem}")
        return _err("NO_OUTPUT", missing)
    if not stat.S_ISREG(mode):
        return _err("INVALID", f"{entry} is not a regular file")

    budget = (spec.get("limits") or {}).get("judge_time_s")
    try:
        outcome = _judge(netlist, path, budget)
    except OSError as e:
        return _err("JUDGE_ERROR", f"judge could not use its scratch files: {e}")
    if not outcome.read_started:
        status = "JUDGE_TIMEOUT" if outcome.timed_out else "JUDGE_ERROR"
        return _err(status, f"judge before reading the pattern file: {_problem(outcome)}")

    r = outcome.record
    if isinstance(r, dict) and r.get("verdict") == "REJECTED":
        return _err("INVALID", f"judge rejected: {r.get('reason', 'no reason')}")
    if isinstance(r, dict) and r.get("verdict") == "ERROR" and r.get("error_kind") == "system_io":
        return _err("JUDGE_ERROR", f"judge {_problem(outcome)}")
    if _accepted(r):
        return dict(status="VALID", objective=None,
                    objectives={"fc": r["fc"], "vectors": r["vectors"]},
                    legal=True, spec_constraint_valid=True,
                    detail={"faults_total": r["faults_total"], "detected": r["detected"],
                            "fault_list_sha256": r.get("fault_list_sha256"),
                            "judge_sha256": r.get("judge_sha256"), "vectors": r["vectors"]})

    problem = _problem(outcome)
    try:
        control = _control(netlist, budget)
    except (OSError, ImportError, ValueError) as e:
        return _err("JUDGE_ERROR", f"judge {problem}; could not prepare the one-vector test: {e}")
    if not control.read_started or not _accepted(control.record):
        status = "JUDGE_TIMEOUT" if control.timed_out else "JUDGE_ERROR"
        return _err(status, f"judge {problem}; on one vector of the same circuit: {_problem(control)}")
    return _err("INVALID", f"the judge {problem} on this pattern set; on one vector of the same circuit it gives a verdict")


def main(argv):
    parser = argparse.ArgumentParser()
    parser.add_argument("--netlist", required=True)
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--solver-s", required=True)
    args = parser.parse_args(argv)
    result = score({"input": args.netlist}, args.output_dir, {})
    status = result["status"]
    print(f"  {status}")
    if status != "VALID":
        print(f"    {result['detail']}")
        return 2 if status in ("JUDGE_ERROR", "JUDGE_TIMEOUT") else 1
    detail = result["detail"]
    print(f"    fc        {result['objectives']['fc']:.6f}   "
          f"({detail['detected']:,} of {detail['faults_total']:,} faults detected)")
    print(f"    vectors   {result['objectives']['vectors']}")
    print(f"    solver_s  {args.solver_s}   (this run only)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
