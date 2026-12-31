"""Scoring adapter for ICCAD 2020 Problem B -- routing with cell movement."""
import os
import re
import stat
import subprocess
import tempfile

ROOT = "/opt/eda-benchmark/evidence"
BASE = os.path.join(ROOT, "work/bench/iccad2020b")
EVAL = os.path.join(BASE, "evaluator")

SCORE = re.compile(
    r"Final score \(reduced gGrid length\)\s*(-?\d+)\s*-\s*(-?\d+)\s*=\s*(-?\d+)")
LENGTH = re.compile(r"Total gGrid length:\s*(-?\d+)")
ERROR = re.compile(r"^\s*\[Error!\]")
INPUT_FAILURE = re.compile(r"<----\s*(?:Read Input Failed|Input\s+Invalid)!")
DECIMAL = re.compile(rb"[+-]?[0-9]+")
WORD = 1 << 64


def signed_reduction(initial, final, printed):
    """`initial - final`, or None if that is not what the evaluator printed.

    The evaluator computes the difference in unsigned 64-bit arithmetic, so a
    routing longer than the input is printed as 2**64 - (final - initial):
    measured on case1, `64 - 68 = 18446744073709551612`. The lengths are
    printed correctly, so the reduction is derived from them and the printed
    value is only checked modulo 2**64.
    """
    delta = initial - final
    if printed not in (delta, delta % WORD):
        return None
    return delta


def parse_reduction(text):
    """(initial, final, reduction) of a run that printed a final score.

    Returns None when the evaluator printed no final-score line. Raises
    ValueError when its own numbers disagree: the last `Total gGrid length:`
    line (and the first, when the run printed two) must match the lengths in
    the score line, and the printed difference must be that routing's
    reduction modulo 2**64.
    """
    m = SCORE.search(text)
    if not m:
        return None
    initial, final, printed = (int(m.group(1)), int(m.group(2)), int(m.group(3)))
    lengths = [int(v) for v in LENGTH.findall(text)]
    # A complete run prints the initial length, then the final one; a log
    # tail may hold only the last. Whatever is there must agree.
    if lengths and (lengths[-1] != final or len(lengths) > 1 and lengths[0] != initial):
        raise ValueError(
            f"evaluator's lengths {lengths} disagree with its score line "
            f"{initial} - {final}")
    delta = signed_reduction(initial, final, printed)
    if delta is None:
        raise ValueError(
            f"evaluator's own arithmetic does not close: "
            f"{initial} - {final} != {printed}")
    return initial, final, delta


def _err(status, detail, objective=None):
    return dict(status=status, objective=objective, legal=None,
                spec_constraint_valid=None, detail=detail)


def _tail(text, width=400):
    return (text or "").strip()[-width:].replace("\n", " ")


def _case_domain(inp):
    """Read the declared grid and names, without evaluating the case's routes."""
    with open(inp, "rb") as stream:
        stream.readline()  # MaxCellMove is enforced by the evaluator.
        boundary = stream.readline().split()
        layer_count = stream.readline().split()
        if len(boundary) != 5 or boundary[0] != b"GGridBoundaryIdx":
            raise ValueError("missing GGridBoundaryIdx")
        if len(layer_count) != 2 or layer_count[0] != b"NumLayer":
            raise ValueError("missing NumLayer")
        first_row, first_col, last_row, last_col = map(int, boundary[1:])
        layers = int(layer_count[1])
        if first_row > last_row or first_col > last_col or layers < 1:
            raise ValueError("invalid grid bounds or layer count")
        nets = set()
        cells = set()
        for line in stream:
            if line.startswith(b"NumRoutes "):
                break
            if line.startswith(b"Net "):
                nets.add(line.split(None, 2)[1])
            elif line.startswith(b"CellInst "):
                cells.add(line.split(None, 2)[1])
        if not nets:
            raise ValueError("missing net declarations")
        if not cells:
            raise ValueError("missing cell instance declarations")
    return first_row, first_col, last_row, last_col, layers, nets, cells


def _decimal_value(field):
    try:
        return int(field)
    except ValueError:
        # The token already matches DECIMAL. Ignore padding before applying
        # Python's limit on the number of digits converted.
        sign = field[:1]
        digits = field[1:] if sign in (b"+", b"-") else field
        value = int(digits.lstrip(b"0") or b"0")
        return -value if sign == b"-" else value


def _count_record(records, key):
    number, fields = next(records, (None, []))
    if len(fields) != 2 or fields[0] != key or not DECIMAL.fullmatch(fields[1]):
        location = f"on line {number}" if number is not None else "before end of file"
        raise ValueError(f"expected {key.decode()} and its count {location}")
    count = _decimal_value(fields[1])
    if count < 0:
        raise ValueError(f"negative {key.decode()} on line {number}")
    return count


def _check_records(stream, domain):
    first_row, first_col, last_row, last_col, layers, nets, cells = domain
    # The text stream handles all line endings. Split the original bytes so
    # names and field separators use the evaluator's byte grammar.
    records = ((i, fields) for i, line in enumerate(stream, 1)
               if (fields := line.encode("latin-1").split(None, 7)))
    count = _count_record(records, b"NumMovedCellInst")
    moved = set()
    for _ in range(count):
        number, fields = next(records, (None, []))
        if len(fields) != 4 or fields[0] != b"CellInst":
            raise ValueError(f"expected {count} CellInst records"
                             + (f"; found a different record on line {number}" if number else ""))
        if fields[1] not in cells:
            raise ValueError(f"unknown cell instance on line {number}")
        if fields[1] in moved:
            raise ValueError(f"cell listed more than once on line {number}")
        if not all(DECIMAL.fullmatch(field) for field in fields[2:]):
            raise ValueError(f"invalid cell coordinates on line {number}")
        moved.add(fields[1])

    count = _count_record(records, b"NumRoutes")
    for index in range(count):
        number, fields = next(records, (None, []))
        if number is None:
            raise ValueError(f"NumRoutes declares {count} records but the file ends after {index}")
        if len(fields) != 7 or not all(DECIMAL.fullmatch(field) for field in fields[:6]):
            raise ValueError(f"expected six integer coordinates and a net name on line {number}")
        if fields[6] not in nets:
            raise ValueError(f"unknown net name on line {number}")
        r1, c1, l1, r2, c2, l2 = map(_decimal_value, fields[:6])
        if not (first_row <= r1 <= last_row and first_row <= r2 <= last_row
                and first_col <= c1 <= last_col and first_col <= c2 <= last_col
                and 1 <= l1 <= layers and 1 <= l2 <= layers):
            raise ValueError(f"route endpoint outside the declared grid or layers on line {number}")

    extra = next(records, None)
    if extra is not None:
        raise ValueError(f"unexpected record after the NumRoutes block on line {extra[0]}")


def _invalid_format(reason):
    return dict(status="INVALID", objective=None, legal=False, spec_constraint_valid=False,
                detail={"kind": "output_format", "reason": str(reason)})


def _output_read_error(error):
    if isinstance(error, PermissionError):
        return _invalid_format(error)
    return _err("JUDGE_ERROR", f"routing file I/O error: {error}")


def _evaluate(inp, out, budget):
    """The evaluator on `out`: `(text, exit status)`.

    The text is stdout followed by stderr. The exit status is None when the
    evaluator did not finish within `budget` seconds; the text is then what it
    had printed before it was killed. With `budget` None (the organiser stated
    no limit on the evaluation) the evaluator is waited for as long as it runs.
    """
    try:
        p = subprocess.run([EVAL, inp, out], capture_output=True, encoding="utf-8", errors="replace",
                           timeout=budget)
    except subprocess.TimeoutExpired as exc:
        parts = [part.decode("utf-8", "replace") if isinstance(part, bytes) else (part or "")
                 for part in (exc.output, exc.stderr)]
        return "".join(parts), None
    return (p.stdout or "") + (p.stderr or ""), p.returncode


def _stage(text):
    """Where the evaluator's text ends, by its own banners."""
    if not text.strip():
        return "not named: the evaluator printed nothing"
    for banner, stage in (("Read Input Success!", "reading the input"),
                          ("Reading Output", "checking the input"),
                          ("Read Output Success!", "reading the output")):
        if banner not in text:
            return stage
    return "checking the output"


def _replay(inp, path):
    """Write to `path` the case's own routes with no cell moved.

    `NumMovedCellInst 0`, then the input's `NumRoutes N` line and the N lines
    after it, copied as they are. True when the input holds exactly that.
    """
    with open(inp, "rb") as src, open(path, "wb") as dst:
        for line in src:
            head = line.split()
            if head[:1] != [b"NumRoutes"]:
                continue
            count = int(head[1])
            dst.write(b"NumMovedCellInst 0\nNumRoutes %d\n" % count)
            copied = 0
            for route in src:
                if copied == count:
                    break
                dst.write(route)
                copied += 1
            return copied == count
    return False


def _control(inp, budget):
    """The same evaluator on the case's own routes replayed unchanged, in a directory of its own."""
    with tempfile.TemporaryDirectory(prefix="iccad2020b-control-") as folder:
        path = os.path.join(folder, "routes.out")
        try:
            built = _replay(inp, path)
        except (OSError, ValueError, IndexError) as exc:
            return "error", f"could not be built: {exc}"
        if not built:
            return "error", "could not be built: the input's NumRoutes block is not as its count says"
        try:
            text, returncode = _evaluate(inp, path, budget)
        except OSError as exc:
            return "error", f"could not start the evaluator: {exc}"
    if returncode is None:
        said = f"did not finish within its {budget:g} s"
        return "timeout", said + (f" (its last words: {_tail(text, 300)})" if text.strip() else "")
    if "Output Valid!" in text or "Output Invalid!" in text:
        return "verdict", _tail(text, 300)
    return "error", "gave no verdict: " + _tail(text)


def score(case, output_dir, spec):
    inp = os.path.join(BASE, case.get("basename") or case["id"] + ".txt")
    if not os.path.exists(inp):
        return _err("JUDGE_ERROR", f"case input missing: {inp}")
    try:
        domain = _case_domain(inp)
    except (OSError, ValueError, IndexError) as exc:
        return _err("JUDGE_ERROR", f"could not read the case grid and names: {exc}")
    if not os.path.isfile(EVAL) or not os.access(EVAL, os.X_OK):
        return _err("JUDGE_ERROR", f"case evaluator missing or not executable: {EVAL}")

    out = os.path.join(output_dir, spec["run"]["entry_output"])
    try:
        info = os.lstat(out)
    except FileNotFoundError:
        return _err("NO_OUTPUT", f"submission wrote no {spec['run']['entry_output']}")
    except OSError as exc:
        return _output_read_error(exc)
    if not stat.S_ISREG(info.st_mode):
        return _invalid_format("submitted routing must be a regular file")
    if info.st_size == 0:
        return dict(status="INVALID", objective=None, legal=False,
                    spec_constraint_valid=False,
                    detail="submitted routing file is empty")
    try:
        with open(out, "r", encoding="latin-1", newline=None) as stream:
            _check_records(stream, domain)
    except OSError as exc:
        return _output_read_error(exc)
    except ValueError as exc:
        return _invalid_format(exc)

    budget = case.get("judge_time_s", spec.get("limits", {}).get("judge_time_s"))
    try:
        text, returncode = _evaluate(inp, out, budget)
    except OSError as exc:
        return _err("JUDGE_ERROR", f"could not start the evaluator: {exc}")
    if INPUT_FAILURE.search(text):
        return _err("JUDGE_ERROR", "evaluator refused the case input: " + _tail(text))

    if returncode is not None and ("<----  Read Output Failed!" in text or "Output Invalid!" in text):
        reasons = [ln.strip() for ln in text.splitlines() if ERROR.match(ln)]
        return dict(status="INVALID", objective=None, legal=False,
                    spec_constraint_valid=False,
                    detail={"kind": "rejected",
                            "reasons": reasons[:8] or ["no [Error!] line; the "
                                                       "evaluator reported the "
                                                       "output as invalid"],
                            "n_reasons": len(reasons)})

    if returncode is None:
        failure = f"did not finish within its {budget:g} s"
    else:
        try:
            parsed = parse_reduction(text)
        except ValueError as exc:
            # The evaluator's own numbers disagree: not something the submission
            # did, so it is never charged to it.
            return _err("JUDGE_ERROR", str(exc))
        if parsed is not None and "Output Valid!" in text:
            initial, final, delta = parsed
            warns = [ln.strip() for ln in text.splitlines() if ln.strip().startswith("[WARN!]")]
            return dict(status="VALID", objective=delta, legal=True,
                        spec_constraint_valid=True,
                        detail={"initial_gcell_length": initial,
                                "final_gcell_length": final,
                                "reduction": delta,
                                "warnings": warns[:5]})
        failure = ("gave no verdict: " + _tail(text) if parsed is None else
                   "printed a score but not `Output Valid!`: " + _tail(text, 300))

    outcome, said = _control(inp, budget)
    if outcome != "verdict":
        return _err("JUDGE_TIMEOUT" if outcome == "timeout" else "JUDGE_ERROR",
                    f"evaluator {failure}; this was on the submission's output. The same evaluator on the case's "
                    f"own routes replayed unchanged {said}")

    reasons = [ln.strip() for ln in text.splitlines() if ERROR.match(ln)]
    own_words = (failure + (f" (its last words: {_tail(text, 300)})" if text.strip() else "")
                 if returncode is None else _tail(text))
    return dict(status="INVALID", objective=None, legal=False,
                spec_constraint_valid=False,
                detail={"kind": "evaluator_stopped",
                        "stage": _stage(text),
                        "reasons": reasons[:8],
                        "n_reasons": len(reasons),
                        "evaluator": own_words,
                        "exit_status": returncode,
                        "control": "the case's own routes replayed unchanged: " + said})
