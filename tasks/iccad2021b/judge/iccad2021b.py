"""Scoring adapter for ICCAD 2021 Problem B -- routing with cell movement advanced.

Extends the ICCAD 2020 Problem B formulation with:
  * per-layer floating-point ``powerFactor`` on each ``Lay`` line,
  * per-net floating-point timing criticality ``weight`` on each ``Net`` line,
  * voltage-area constraints (``NumVoltageAreas``, appearing after ``NumRoutes``
    in every official case file), binding listed cell instances to their
    voltage area's gGrids.

**Higher is better**; the objective is the weighted gGrid length reduction
reported by the official evaluator:

    Final score (reduced gGrid length) <initial> - <final> = <reduction>

Unlike ICCAD 2020 B's unsigned-64 wraparound, the ICCAD 2021 B evaluator clamps
valid routings longer than the initial routing explicitly:

    However the gGrid length <final> is larger initial route gGrid length. (<initial>)
    Final score = 0

Floating-point numbers are printed with C++ ``std::cout`` default precision
(6 significant digits, scientific notation above 1e6 such as ``1.52927e+06``),
so ``parse_reduction`` parses general scientific-notation floats and returns the
evaluator's printed reduction (computed before output rounding) when
``final <= initial``, or ``0.0`` when the evaluator reports the clamped
worse-than-initial path.

## Hardened checks before spawning the evaluator

Measured on the official binary:
  * Extra trailing lines after ``NumRoutes`` print ``[Error!] Reading extra
    lines!`` *after* ``<----    Output Valid!     ---->`` and still print a
    score. The adapter rejects any trailing records before invoking the binary.
  * Voltage-area violations print ``Error: cell <name> violates voltage area
    constraint!`` (without brackets) alongside ``<---- Output Invalid! ---->``;
    the adapter captures both ``[Error!]`` and ``Error:`` lines.
  * The binary writes ``*.dmd`` files into its working directory when given
    relative paths; the adapter executes it inside a private temporary directory.
  * Control replay copies strictly the ``NumRoutes`` count of route lines so it
    never copies the trailing ``NumVoltageAreas`` section.
"""
import math
import os
import re
import stat
import subprocess
import tempfile

ROOT = "/opt/eda-benchmark/evidence"
BASE = os.path.join(ROOT, "work/bench/iccad2021b")
EVAL = os.path.join(BASE, "evaluator")

FLOAT = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"
SCORE = re.compile(
    rf"Final score \(reduced gGrid length\)\s*({FLOAT})\s*-\s*({FLOAT})\s*=\s*({FLOAT})"
)
WORSE = re.compile(
    rf"However the gGrid length\s+({FLOAT})\s+is larger initial route gGrid length\.\s*\(({FLOAT})\)"
)
CLAMPED_ZERO = re.compile(r"Final score\s*=\s*0(?:\.0+)?\b")
LENGTH = re.compile(rf"Total gGrid length:\s*({FLOAT})")
ERROR = re.compile(r"^\s*(?:\[Error!\]|Error:)")
INPUT_FAILURE = re.compile(r"<----\s*(?:Read Input Failed|Input\s+Invalid)!")
DECIMAL = re.compile(rb"[+-]?[0-9]+")


def parse_reduction(text):
    """Return ``(initial, final, reduction, worse_than_initial)`` or ``None``.

    Returns ``None`` if the evaluator printed neither the normal reduction line
    nor the clamped-zero worse-than-initial message. Raises ``ValueError`` if
    the evaluator's own printed numbers contradict one another beyond the
    6-significant-digit ``std::cout`` formatting tolerance.
    """
    lengths = [float(v) for v in LENGTH.findall(text)]

    m = SCORE.search(text)
    if m:
        initial, final, printed = float(m.group(1)), float(m.group(2)), float(m.group(3))
        if not (math.isfinite(initial) and math.isfinite(final) and math.isfinite(printed)):
            raise ValueError(f"evaluator printed non-finite score numbers: {m.group(0)}")
        if lengths:
            if not math.isclose(lengths[-1], final, rel_tol=1e-5, abs_tol=1e-5):
                raise ValueError(
                    f"evaluator final length {lengths[-1]} disagrees with score line {final}"
                )
            if len(lengths) > 1 and not math.isclose(lengths[0], initial, rel_tol=1e-5, abs_tol=1e-5):
                raise ValueError(
                    f"evaluator initial length {lengths[0]} disagrees with score line {initial}"
                )
        # C++ default ostream prints 6 significant digits, so initial and final
        # can each round by up to 0.5e-5 * magnitude while `printed` was
        # computed from full-precision doubles before printing.
        scale = max(abs(initial), abs(final), 1.0)
        tol = max(1e-4, 2e-5 * scale)
        if abs((initial - final) - printed) > tol:
            raise ValueError(
                f"evaluator arithmetic does not close within float precision: "
                f"{initial} - {final} != {printed}"
            )
        if printed < -1e-6:
            raise ValueError(f"unexpected negative printed reduction: {printed}")
        return initial, final, max(0.0, printed), False

    mw = WORSE.search(text)
    if mw and CLAMPED_ZERO.search(text):
        final, initial = float(mw.group(1)), float(mw.group(2))
        if not (math.isfinite(initial) and math.isfinite(final)):
            raise ValueError(f"evaluator printed non-finite lengths: {mw.group(0)}")
        if lengths:
            if not math.isclose(lengths[-1], final, rel_tol=1e-5, abs_tol=1e-5):
                raise ValueError(
                    f"evaluator final length {lengths[-1]} disagrees with clamped line {final}"
                )
            if len(lengths) > 1 and not math.isclose(lengths[0], initial, rel_tol=1e-5, abs_tol=1e-5):
                raise ValueError(
                    f"evaluator initial length {lengths[0]} disagrees with clamped line {initial}"
                )
        return initial, final, 0.0, True

    return None


def _err(status, detail, objective=None):
    return dict(status=status, objective=objective, legal=None,
                spec_constraint_valid=None, detail=detail)


def _tail(text, width=400):
    return (text or "").strip()[-width:].replace("\n", " ")


def _case_domain(inp):
    """Read declared grid bounds, layer count, net names and cell instance names."""
    with open(inp, "rb") as stream:
        first = stream.readline().split()
        boundary = stream.readline().split()
        layer_count = stream.readline().split()
        if len(first) != 2 or first[0] != b"MaxCellMove":
            raise ValueError("missing MaxCellMove")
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
    records = ((i, fields) for i, line in enumerate(stream, 1)
               if (fields := line.encode("latin-1").split(None, 7)))
    count = _count_record(records, b"NumMovedCellInst")
    moved = set()
    for _ in range(count):
        number, fields = next(records, (None, []))
        if len(fields) != 4 or fields[0] != b"CellInst":
            raise ValueError(
                f"expected {count} CellInst records"
                + (f"; found a different record on line {number}" if number else "")
            )
        if fields[1] not in cells:
            raise ValueError(f"unknown cell instance on line {number}")
        if fields[1] in moved:
            raise ValueError(f"cell listed more than once on line {number}")
        if not all(DECIMAL.fullmatch(field) for field in fields[2:]):
            raise ValueError(f"invalid cell coordinates on line {number}")
        row, col = _decimal_value(fields[2]), _decimal_value(fields[3])
        if not (first_row <= row <= last_row and first_col <= col <= last_col):
            raise ValueError(f"moved cell outside declared grid bounds on line {number}")
        moved.add(fields[1])

    count = _count_record(records, b"NumRoutes")
    for index in range(count):
        number, fields = next(records, (None, []))
        if number is None:
            raise ValueError(
                f"NumRoutes declares {count} records but the file ends after {index}"
            )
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
    """Run the official evaluator in an isolated temporary directory."""
    with tempfile.TemporaryDirectory(prefix="iccad2021b-eval-") as work:
        try:
            p = subprocess.run(
                [EVAL, inp, out],
                cwd=work,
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


def _stage(text):
    if not text.strip():
        return "not named: the evaluator printed nothing"
    for banner, stage in (("Read Input Success!", "reading the input"),
                          ("Reading Output", "checking the input"),
                          ("Read Output Success!", "reading the output")):
        if banner not in text:
            return stage
    return "checking the output"


def _replay(inp, path):
    """Write to ``path`` the case's initial routes with zero moved cells.

    Stops strictly after ``count`` route lines so the trailing
    ``NumVoltageAreas`` block is never copied into the control output.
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
    with tempfile.TemporaryDirectory(prefix="iccad2021b-control-") as folder:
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

    if returncode is not None and ("Read Output Failed!" in text or "Output Invalid!" in text):
        reasons = [ln.strip() for ln in text.splitlines() if ERROR.match(ln)]
        return dict(status="INVALID", objective=None, legal=False,
                    spec_constraint_valid=False,
                    detail={"kind": "rejected",
                            "reasons": reasons[:8] or [
                                "evaluator reported the output as invalid"
                            ],
                            "n_reasons": len(reasons)})

    if returncode is None:
        failure = f"did not finish within its {budget:g} s"
    else:
        try:
            parsed = parse_reduction(text)
        except ValueError as exc:
            return _err("JUDGE_ERROR", str(exc))
        if parsed is not None and "Output Valid!" in text:
            errors = [ln.strip() for ln in text.splitlines() if ERROR.match(ln)]
            if errors:
                return dict(status="INVALID", objective=None, legal=False,
                            spec_constraint_valid=False,
                            detail={"kind": "rejected",
                                    "reasons": errors[:8],
                                    "n_reasons": len(errors)})
            initial, final, reduction, worse = parsed
            warns = [ln.strip() for ln in text.splitlines() if ln.strip().startswith("[WARN!]")]
            return dict(status="VALID", objective=reduction, legal=True,
                        spec_constraint_valid=True,
                        detail={"initial_weighted_length": initial,
                                "final_weighted_length": final,
                                "reduction": reduction,
                                "worse_than_initial": worse,
                                "warnings": warns[:5]})
        failure = (
            "gave no verdict: " + _tail(text) if parsed is None else
            "printed a score but not `Output Valid!`: " + _tail(text, 300)
        )

    outcome, said = _control(inp, budget)
    if outcome != "verdict":
        return _err(
            "JUDGE_TIMEOUT" if outcome == "timeout" else "JUDGE_ERROR",
            f"evaluator {failure}; this was on the submission's output. The same evaluator "
            f"on the case's own routes replayed unchanged {said}",
        )

    reasons = [ln.strip() for ln in text.splitlines() if ERROR.match(ln)]
    own_words = (
        failure + (f" (its last words: {_tail(text, 300)})" if text.strip() else "")
        if returncode is None else _tail(text)
    )
    return dict(status="INVALID", objective=None, legal=False,
                spec_constraint_valid=False,
                detail={"kind": "evaluator_stopped",
                        "stage": _stage(text),
                        "reasons": reasons[:8],
                        "n_reasons": len(reasons),
                        "evaluator": own_words,
                        "exit_status": returncode,
                        "control": "the case's own routes replayed unchanged: " + said})
