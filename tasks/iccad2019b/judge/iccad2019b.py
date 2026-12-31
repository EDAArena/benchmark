"""Scoring adapter for ICCAD 2019 Problem B -- system-level FPGA routing with TDM.

Given an undirected inter-FPGA graph (unit edge capacity), two-pin and
multi-pin nets, and net groups, route every net and assign a positive even TDM
ratio to each net-edge usage so that every edge satisfies
``sum(1 / tdm_ratio) <= 1``. **Lower is better**; the objective is the maximum
total TDM ratio over all net groups.

## Official evaluator behavior (`evaluater_V3`)

Measured directly against the official binary:
  * Exits with status 0 even on syntax, connectivity, odd-TDM, or capacity
    errors; stdout carries either ``No error, maximum total TDM ratio of all
    net groups is: <N>`` or ``Error! ...`` diagnostics.
  * Runs cleanly on read-only input and output files.
  * Does not enforce the FAQ A61 soft ``<= 4294967296`` per-edge TDM upper
    bound in the compiled binary; the adapter enforces ``2 <= tdm <= 4294967296``
    and even parity, exact net block count ``Nw``, valid edge IDs ``[0, Ne)``,
    and no trailing records before spawning ``evaluater_V3``.
  * Control attribution on crash/timeout/no-verdict runs ``evaluater_V3`` on
    the same case input with an empty output file; a clean ``Error! Syntax
    error.`` verdict proves the input and binary are sound so the failure is
    attributed to the submission as ``INVALID``.
"""
import os
import re
import stat
import subprocess
import tempfile

ROOT = "/opt/eda-benchmark/evidence"
BASE = os.path.join(ROOT, "work/bench/iccad2019b")
EVAL = os.path.join(BASE, "evaluater_V3")

SCORE = re.compile(r"No error,\s*maximum total TDM ratio of all net groups is:\s*(\d+)")
ERROR = re.compile(r"^\s*Error!", re.IGNORECASE)
DECIMAL = re.compile(rb"[+-]?[0-9]+")
MAX_TDM_RATIO = 4294967296  # FAQ A61 (2**32)


def _err(status, detail, objective=None):
    return dict(status=status, objective=objective, legal=None,
                spec_constraint_valid=None, detail=detail)


def _invalid_format(reason):
    return dict(status="INVALID", objective=None, legal=False, spec_constraint_valid=False,
                detail={"kind": "output_format", "reason": str(reason)})


def _output_read_error(error):
    if isinstance(error, PermissionError):
        return _invalid_format(error)
    return _err("JUDGE_ERROR", f"routing file I/O error: {error}")


def _tail(text, width=400):
    return (text or "").strip()[-width:].replace("\n", " ")


def _case_header(inp):
    with open(inp, "rb") as f:
        line = f.readline()
    fields = line.split()
    if len(fields) != 4 or not all(DECIMAL.fullmatch(tok) for tok in fields):
        raise ValueError("invalid header line; expected four integers Nf Ne Nw Ng")
    nf, ne, nw, ng = map(int, fields)
    if nf < 1 or ne < 1 or nw < 1 or ng < 1:
        raise ValueError(f"non-positive header counts: {(nf, ne, nw, ng)}")
    return nf, ne, nw, ng


def _int_value(tok):
    try:
        return int(tok)
    except ValueError:
        sign = tok[:1]
        digits = tok[1:] if sign in (b"+", b"-") else tok
        val = int(digits.lstrip(b"0") or b"0")
        return -val if sign == b"-" else val


def _check_records(stream, ne, nw):
    """Validate exact net block structure, edge bounds, and even TDM ratios."""
    records = ((i, fields) for i, line in enumerate(stream, 1)
               if (fields := line.encode("latin-1").split(None, 3)))
    for net_id in range(nw):
        line_no, fields = next(records, (None, []))
        if line_no is None:
            raise ValueError(f"expected {nw} net blocks; file ended before net {net_id}")
        if len(fields) != 1 or not DECIMAL.fullmatch(fields[0]):
            raise ValueError(
                f"expected edge count for net {net_id} on line {line_no}"
            )
        edge_count = _int_value(fields[0])
        if edge_count < 0:
            raise ValueError(f"negative edge count for net {net_id} on line {line_no}")
        if edge_count > ne:
            raise ValueError(
                f"edge count {edge_count} exceeds Ne={ne} for net {net_id} on line {line_no}"
            )
        used = set()
        for idx in range(edge_count):
            e_line, e_fields = next(records, (None, []))
            if e_line is None:
                raise ValueError(
                    f"net {net_id} declares {edge_count} edges but file ended after {idx}"
                )
            if len(e_fields) != 2 or not (DECIMAL.fullmatch(e_fields[0]) and DECIMAL.fullmatch(e_fields[1])):
                raise ValueError(
                    f"expected '<edge_id> <tdm_ratio>' for net {net_id} on line {e_line}"
                )
            edge_id = _int_value(e_fields[0])
            tdm = _int_value(e_fields[1])
            if not (0 <= edge_id < ne):
                raise ValueError(
                    f"edge id {edge_id} out of range [0, {ne}) on line {e_line}"
                )
            if edge_id in used:
                raise ValueError(f"edge {edge_id} listed twice on net {net_id} (FAQ A41)")
            used.add(edge_id)
            if tdm < 2 or tdm % 2 != 0:
                raise ValueError(
                    f"TDM ratio {tdm} on line {e_line} must be a positive even integer >= 2"
                )
            if tdm > MAX_TDM_RATIO:
                raise ValueError(
                    f"TDM ratio {tdm} on line {e_line} exceeds limit {MAX_TDM_RATIO}"
                )
    extra = next(records, None)
    if extra is not None:
        raise ValueError(f"unexpected record after the last net block on line {extra[0]}")


def _evaluate(inp, out, budget):
    try:
        p = subprocess.run(
            [EVAL, inp, out],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=budget,
        )
    except subprocess.TimeoutExpired as exc:
        parts = [
            part.decode("utf-8", "replace") if isinstance(part, bytes) else (part or "")
            for part in (exc.output, exc.stderr)
        ]
        return "".join(parts), None
    return (p.stdout or "") + (p.stderr or ""), p.returncode


def _control(inp, budget):
    """Run evaluater_V3 on the same input with an empty output file.

    On a healthy binary and valid input, evaluater_V3 loads the graph and
    prints ``Error! Syntax error.``.
    """
    with tempfile.TemporaryDirectory(prefix="iccad2019b-control-") as folder:
        empty = os.path.join(folder, "empty.out")
        open(empty, "wb").close()
        try:
            text, returncode = _evaluate(inp, empty, budget)
        except OSError as exc:
            return "error", f"could not start the evaluator: {exc}"
    if returncode is None:
        said = f"did not finish within its {budget:g} s"
        return "timeout", said + (f" (its last words: {_tail(text, 300)})" if text.strip() else "")
    if any(ERROR.match(ln) for ln in text.splitlines()) or SCORE.search(text):
        return "verdict", _tail(text, 300)
    return "error", "gave no verdict: " + _tail(text)


def score(case, output_dir, spec):
    inp = os.path.join(BASE, case.get("basename") or case["id"] + ".txt")
    if not os.path.exists(inp):
        return _err("JUDGE_ERROR", f"case input missing: {inp}")
    try:
        nf, ne, nw, ng = _case_header(inp)
    except (OSError, ValueError) as exc:
        return _err("JUDGE_ERROR", f"could not read case header: {exc}")
    if not os.path.isfile(EVAL) or not os.access(EVAL, os.X_OK):
        return _err("JUDGE_ERROR", f"case evaluator missing or not executable: {EVAL}")

    out = os.path.join(output_dir, spec["run"]["entry_output"])
    try:
        info = os.lstat(out)
    except FileNotFoundError:
        return _err("NO_OUTPUT", f"submission wrote no {spec['run']['entry_output']}")
    except OSError as exc:
        return _output_read_error(exc)
    if stat.S_ISDIR(info.st_mode):
        return _invalid_format("submitted routing path is a directory, not a regular file")
    if not stat.S_ISREG(info.st_mode):
        return _invalid_format("submitted routing must be a regular file")
    if info.st_size == 0:
        return dict(status="INVALID", objective=None, legal=False,
                    spec_constraint_valid=False,
                    detail="submitted routing file is empty")

    try:
        with open(out, "r", encoding="latin-1", newline=None) as stream:
            _check_records(stream, ne, nw)
    except OSError as exc:
        return _output_read_error(exc)
    except ValueError as exc:
        return _invalid_format(exc)

    budget = case.get("judge_time_s", spec.get("limits", {}).get("judge_time_s"))
    try:
        text, returncode = _evaluate(inp, out, budget)
    except OSError as exc:
        return _err("JUDGE_ERROR", f"could not start the evaluator: {exc}")

    # Check if the evaluator failed while reading the trusted input graph.
    if returncode is not None and "start read FPGA graph file" in text and "start read user output file" not in text:
        if any(ERROR.match(ln) for ln in text.splitlines()):
            return _err("JUDGE_ERROR", "evaluator refused the case input: " + _tail(text))

    errors = [ln.strip() for ln in text.splitlines() if ERROR.match(ln)]
    if returncode is not None and errors:
        return dict(status="INVALID", objective=None, legal=False,
                    spec_constraint_valid=False,
                    detail={"kind": "rejected",
                            "reasons": errors[:8],
                            "n_reasons": len(errors)})

    if returncode is None:
        failure = f"did not finish within its {budget:g} s"
    else:
        m = SCORE.search(text)
        if m and returncode == 0:
            obj = int(m.group(1))
            return dict(status="VALID", objective=obj, legal=True,
                        spec_constraint_valid=True,
                        detail={"max_group_tdm": obj,
                                "nf": nf, "ne": ne, "nw": nw, "ng": ng})
        failure = f"gave no verdict (rc={returncode}): " + _tail(text)

    outcome, said = _control(inp, budget)
    if outcome != "verdict":
        return _err(
            "JUDGE_TIMEOUT" if outcome == "timeout" else "JUDGE_ERROR",
            f"evaluator {failure}; this was on the submission's output. The same evaluator "
            f"on an empty control output {said}",
        )

    own_words = (
        failure + (f" (its last words: {_tail(text, 300)})" if text.strip() else "")
        if returncode is None else _tail(text)
    )
    return dict(status="INVALID", objective=None, legal=False,
                spec_constraint_valid=False,
                detail={"kind": "evaluator_stopped",
                        "evaluator": own_words,
                        "exit_status": returncode,
                        "control": "empty control output: " + said})
