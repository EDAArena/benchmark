"""Check equivalence, then take the reported cost from the case's estimator."""
import json
import math
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile

from evaluation import iccad24a_oracle

ROOT = "/opt/eda-benchmark/evidence"
EQUIV = os.path.join(ROOT, "tools/iccad24a/equiv.py")
EQUIV_TIMEOUT = None      # the equivalence proof, a check of the benchmark's own (equiv.py)
ESTIMATOR_TIMEOUT = None  # the case's cost estimator on the submitted netlist: the contest's own measure
CONTROL_TIMEOUT = 30      # the control's own budget, which decides whose failure an evaluation without a verdict is
GATE_STARTED = "checking submitted netlist"

_NUMBER = r"[-+]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][-+]?[0-9]+)?"
_COST_RECORD = re.compile(rf"\s*cost\s*=\s*({_NUMBER})\s*", re.I)
_COST_LINE = re.compile(r"cost\s*=", re.I)
_PARSE_ERROR = re.compile(r"^(?:syntax error|unexpected character)", re.I)
_SEMANTIC_ERROR = re.compile(r"^(?:Error: module name error|Line: \d+ error:)", re.I)
_TOP_NAME = re.compile(r"[A-Za-z_][A-Za-z_0-9$]*")
_COST_WRITE_ERROR = "estimator could not write its cost file:"
PARSE_HINT = ("the estimator accepts only `module name(ports); input ...; "
              "output ...; wire ...;` and library-cell instances; an ANSI port "
              "list, `input wire`/`output wire`, `assign` and CRLF line endings "
              "are rejected")


def _err(status, detail):
    return dict(status=status, objective=None, legal=None,
                spec_constraint_valid=None, detail=detail)


def _invalid_output(detail):
    return dict(status="INVALID", objective=None, legal=False,
                spec_constraint_valid=False, detail=detail)


def _rejected(detail):
    # Equivalence passed, but the official estimator did not produce a cost.
    return dict(status="INVALID", objective=None, legal=True,
                spec_constraint_valid=False, detail=detail)


def _diagnostic(log):
    lines = []
    for line in log.strip().splitlines():
        if not line.strip() or _COST_LINE.search(line):
            break
        lines.append(line.strip())
    return " ".join(lines)[:1000]


def estimator_verdict(returncode, log, cost_text, read_error=None, cost_file=None):
    message = _diagnostic(log)
    if cost_file and f"can't open file '{cost_file}' to write" in log:
        return _err("JUDGE_ERROR", f"{_COST_WRITE_ERROR} {message}")
    if returncode > 0 and _SEMANTIC_ERROR.match(message):
        return _rejected(f"estimator rejected the netlist: {message}")
    if returncode != 0:
        return _err("JUDGE_ERROR", f"estimator exited {returncode}: {message or 'no message'}")
    if _PARSE_ERROR.match(message):
        return _rejected(f"estimator could not parse the netlist: {message} ({PARSE_HINT})")
    if cost_text is None:
        if _COST_LINE.search(log):
            return _err("JUDGE_ERROR", f"estimator reported a cost but wrote no cost file: {read_error}")
        return _err("JUDGE_ERROR", f"cannot read estimator output: {read_error}; {message}")
    record = _COST_RECORD.fullmatch(cost_text)
    if record:
        cost = float(record[1])
        if math.isfinite(cost):
            return dict(status="VALID", objective=cost, legal=True,
                        spec_constraint_valid=True, detail=None)
    return _err("JUDGE_ERROR", f"estimator wrote no finite cost: {cost_text[:100]!r}")


def _estimator_run(estimator, lib, netlist, cost_file, timeout):
    try:
        result = subprocess.run([estimator, "-library", lib, "-netlist", netlist, "-output", str(cost_file)],
                                capture_output=True, text=True, errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        return _err("JUDGE_TIMEOUT", f"estimator exceeded {timeout} s")
    except MemoryError:
        return _err("JUDGE_ERROR", "estimator exhausted memory while returning its result")
    cost, read_error = None, None
    try:
        cost = cost_file.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError as error:
        read_error = str(error)
    return estimator_verdict(result.returncode, result.stdout + result.stderr,
                             cost, read_error, str(cost_file))


def _control(case, top):
    """The case's own estimator on a netlist of the judge's own: `(gave, words)`."""
    try:
        with tempfile.TemporaryDirectory(prefix="iccad24a_control_") as directory:
            work = Path(directory)
            (work / "reference.v").write_text(
                f"module {top}(a,b,y);\ninput a,b;\noutput y;\nand_1 g(a,b,y);\nendmodule\n", encoding="ascii")
            control = _estimator_run(case["input_estimator"], case["input_lib"], str(work / "reference.v"),
                                     work / "control.txt", CONTROL_TIMEOUT)
    except OSError as error:
        return False, f"cannot run estimator or use judge's files: {error}"
    return control["status"] == "VALID", control["detail"]


def _cost(case, out, top):
    estimator, lib = case["input_estimator"], case["input_lib"]
    try:
        with tempfile.TemporaryDirectory(prefix="iccad24a_cost_") as directory:
            verdict = _estimator_run(estimator, lib, out, Path(directory) / "cost.txt", ESTIMATOR_TIMEOUT)
    except OSError as error:
        return _err("JUDGE_ERROR", f"cannot run estimator or use judge's files: {error}")
    if verdict["status"] in ("VALID", "INVALID") or verdict["detail"].startswith(_COST_WRITE_ERROR):
        return verdict
    gave, control = _control(case, top)
    if gave:
        return _rejected(verdict["detail"])
    return _err(verdict["status"], f'{verdict["detail"]}; estimator control: {control}')


def _equiv_no_verdict(detail, status, output_read):
    if output_read:
        try:
            control = subprocess.run(["python3", "-I", EQUIV, "--selftest"], capture_output=True,
                                     text=True, timeout=CONTROL_TIMEOUT)
            if control.returncode == 0 and "4/4 passed" in control.stdout.splitlines()[-1:]:
                return _invalid_output(detail)
            detail += "; equivalence self-test failed"
        except (OSError, subprocess.TimeoutExpired) as error:
            detail += f"; equivalence self-test failed: {error}"
    return _err(status, detail)


def _equivalence(case, out):
    try:
        result = subprocess.run(["python3", "-I", EQUIV, "--gold", case["input"],
                                 "--gate", out, "--library", case["input_lib"], "--json", "--progress"],
                                capture_output=True, text=True, errors="replace", timeout=EQUIV_TIMEOUT)
    except subprocess.TimeoutExpired as error:
        partial = error.stdout or b""
        if isinstance(partial, bytes):
            partial = partial.decode("utf-8", "replace")
        return None, _equiv_no_verdict("equivalence process timed out", "JUDGE_TIMEOUT",
                                      GATE_STARTED in partial.splitlines())
    except OSError as error:
        return None, _err("JUDGE_ERROR", f"cannot start equivalence check: {error}")
    lines = result.stdout.splitlines()
    try:
        proof = json.loads(lines[-1])
        if not isinstance(proof, dict) or "equivalent" not in proof:
            raise ValueError("missing equivalence verdict")
        equivalent = proof["equivalent"]
        status, detail, top = (proof.get(key) for key in ("status", "detail", "top"))
        if equivalent is not None and type(equivalent) is not bool:
            raise ValueError("malformed equivalence verdict")
        if not isinstance(status, str) or not isinstance(detail, str):
            raise ValueError("incomplete equivalence verdict")
        if equivalent is True and (not isinstance(top, str) or not _TOP_NAME.fullmatch(top)):
            raise ValueError("missing or malformed gold top-module name")
        if result.returncode != (0 if equivalent is True else 1):
            raise ValueError(f"unexpected equivalence process exit {result.returncode}")
    except (IndexError, ValueError) as error:
        detail = f"equivalence process returned no verdict: {result.stderr[-500:] or error}"
        return None, _equiv_no_verdict(detail, "JUDGE_ERROR", GATE_STARTED in lines)
    if proof["equivalent"] is True:
        return proof["top"], None
    if proof["equivalent"] is False:
        return None, _invalid_output(f'equivalence check rejected the output: {proof["detail"]}')
    status = "JUDGE_TIMEOUT" if proof["status"].endswith("_TIMEOUT") else "JUDGE_ERROR"
    return None, _err(status, f'equivalence check inconclusive: {proof["status"]} {proof["detail"]}')


def _score_oracle_submission(case, out):
    # Run equivalence against exactly the view provided to the solver. Only
    # the official cost estimator uses the case's original module name.
    source = Path(case["input"])
    try:
        public = iccad24a_oracle.public_netlist(source)
        top, _ = iccad24a_oracle.module_name(source.read_bytes())
    except (OSError, ValueError) as error:
        return _err("JUDGE_ERROR", f"Cannot prepare the input netlist: {error}")
    with tempfile.TemporaryDirectory(prefix="iccad24a_oracle_verdict_") as directory:
        work = Path(directory)
        gold, restored = work / "gold.v", work / "restored.v"
        gold.write_bytes(public)
        try:
            iccad24a_oracle.restore_netlist(out, restored, top)
        except ValueError as error:
            return _invalid_output(str(error))
        _, refusal = _equivalence(case | {"input": str(gold)}, out)
        if refusal is not None:
            return refusal
        verdict = _cost(case, str(restored), top.decode())
        if verdict["detail"]:
            verdict["detail"] = verdict["detail"].replace(top.decode(), iccad24a_oracle.PUBLIC_TOP.decode())
        return verdict


def score(case, output_dir, spec):
    for what, filename in (("input netlist", case.get("input")), ("library", case.get("input_lib")),
                           ("cost estimator", case.get("input_estimator")), ("equivalence program", EQUIV)):
        if not filename or not os.path.isfile(filename) or not os.access(filename, os.R_OK):
            return _err("JUDGE_ERROR", f"cannot read judge's {what}")
    if not os.access(case["input_estimator"], os.X_OK):
        return _err("JUDGE_ERROR", "judge's cost estimator is not executable")
    for tool in ("python3", os.environ.get("YOSYS", "yosys"), os.environ.get("ABC", "yosys-abc")):
        if not shutil.which(tool):
            return _err("JUDGE_ERROR", f"equivalence tool not available: {tool}")

    entry = spec["run"]["entry_output"]
    out = os.path.join(output_dir, entry)
    try:
        mode = os.lstat(out).st_mode
    except FileNotFoundError:
        return _err("NO_OUTPUT", f"submission wrote no {entry}")
    except PermissionError as error:
        return _invalid_output(f"cannot read {entry}: {error.strerror or error}")
    except OSError as error:
        return _err("JUDGE_ERROR", f"judge could not inspect {entry}: {error}")
    if not stat.S_ISREG(mode):
        return _invalid_output(f"{entry} {'is a directory' if stat.S_ISDIR(mode) else 'is not a regular file'}; "
                               f"the judge reads one regular file named {entry}")
    try:
        with open(out, "rb") as handle:
            handle.read(1)
    except (PermissionError, FileNotFoundError, IsADirectoryError, MemoryError) as error:
        return _invalid_output(f"cannot read {entry}: {error}")
    except OSError as error:
        return _err("JUDGE_ERROR", f"judge could not read {entry}: {error}")

    if spec["run"].get("estimator_oracle"):
        return _score_oracle_submission(case, out)
    top, refusal = _equivalence(case, out)
    if refusal is not None:
        return refusal
    return _cost(case, out, top)
