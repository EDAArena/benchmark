"""Candidate scoring adapter with validation and attribution for the ISPD 2024 evaluator with explicit-edge connectivity."""

import hashlib
import mmap
import os
import stat
from pathlib import Path
import re
import signal
import subprocess
import tempfile
import time

from adapters.ispd2024_gr_cost import EVALUATOR, classify


_ASSERTION = re.compile(
    r"evaluator(?:_v3)?\.cpp:(\d+): .*NVR_DB::read_gr_solution.*Assertion `0' failed"
)
_INTEGER = (re.compile(rb"[+-]?[0-9]+"), re.compile(r"[+-]?[0-9]+"))
_INLINE_SPACE = rb"[ \t\r\v\f]"
_AXES = ("x", "y", "layer") * 2
_CHUNK_BYTES = 64 << 20
_INT32_MAX = 2**31 - 1


def _resource_geometry(cap):
    # The shipped resource layout has four header lines and one capacity row
    # per y grid point after every layer record.
    with Path(cap).open() as stream:
        count, width, height = map(int, next(stream).split())
        if min(count, width, height) < 1:
            raise ValueError("Non-positive routing grid dimensions")
        if any(len(next(stream).split()) != size
               for size in (count + 2, width - 1, height - 1)):
            raise ValueError("Unexpected routing resource header layout")
        layers = []
        for index in range(count):
            name, direction, length = next(stream).split()
            float(length)
            if direction not in {"0", "1"}:
                raise ValueError(f"Unexpected layer direction: {direction}")
            # The evaluator keeps its default unroutable layer at index 0.
            layers.append((name, int(direction) if index else None))
            for _ in range(height):
                next(stream)
    return width, height, layers


def _segment_values(line):
    """The six integers the official `operator>>` reads from a segment line, or None.

    Whitespace separates the fields exactly as it does for the evaluator; a line
    with too few fields may use uninitialized values there.
    """
    fields = line.split()
    integer = _INTEGER[isinstance(line, str)]
    if len(fields) != 6 or any(integer.fullmatch(field) is None for field in fields):
        return None
    return [int(field) for field in fields]


def _range_pattern(limit):
    """Regular expression for the decimal integers 0..limit, written without leading zeros.

    Alternatives are ordered by how many integers each covers, which is what the
    evaluator's routing lines hit most often.
    """
    digits = str(limit)
    groups = []
    for length in range(1, len(digits)):
        groups.append((10 ** length - 10 ** (length - 1),
                       "[1-9]" + (r"\d{%d}" % (length - 1) if length > 1 else "")))
    for index, digit in enumerate(digits):
        low, high = (1 if index == 0 else 0), int(digit) - 1
        if high < low:
            continue
        stem = digits[:index] + ("[%d-%d]" % (low, high) if low < high else str(low))
        rest = len(digits) - index - 1
        groups.append(((high - low + 1) * 10 ** rest,
                       stem + (r"\d{%d}" % rest if rest else "")))
    groups.sort(key=lambda group: -group[0])
    return "(?:" + "|".join(pattern for _, pattern in groups) + "|" + digits + "|0)"


def _name_digests(net, deadline=None):
    """Digests of the nonempty net names read by the evaluator."""
    names = set()
    add = names.add
    with Path(net).open("rb") as stream:
        for index, line in enumerate(stream):
            if index & 0x3ffff == 0:
                _check_deadline(deadline)
            if b"(" in line or b")" in line:
                continue
            name = line[:-1] if line[-1:] == b"\n" else line
            if name:
                add(hashlib.blake2b(name, digest_size=16).digest())
    return names


class _CaseInputError(Exception):
    """The routing check could not prepare its case data."""


def _check_deadline(deadline):
    if deadline is not None and time.monotonic() >= deadline:
        raise TimeoutError("routing check exceeded the evaluation deadline")


def _grid_fields(sizes):
    fields = []
    for size in sizes:
        magnitude = _range_pattern(size - 1).encode("ascii")
        # Cover every decimal spelling of an in-grid value in the fast scan.
        # Possessive repetitions avoid backtracking over padding.
        fields.append(rb"(?:\+?0*+" + magnitude + rb"|[+-]?0++)")
    return _INLINE_SPACE + b"*+" + (_INLINE_SPACE + b"++").join(fields) + _INLINE_SPACE + b"*+"


def _segment_rule(line, sizes):
    fields = line.split()
    if len(fields) != 6 or any(_INTEGER[0].fullmatch(field) is None for field in fields):
        return "segment line is not exactly six integers"
    for axis, size, field in zip(_AXES, sizes, fields):
        signed = field.startswith(b"-")
        digits = field.lstrip(b"+-").lstrip(b"0") or b"0"
        bound = str(size - 1).encode("ascii")
        if ((signed and digits != b"0") or len(digits) > len(bound)
                or (len(digits) == len(bound) and digits > bound)):
            return f"{axis}={field[:40].decode('ascii')} is outside the grid (0..{size - 1})"
    return None


def segment_defect(cap, net, output, chunk_bytes=_CHUNK_BYTES, deadline=None):
    """Check the block structure and the six in-grid integers on each segment."""
    try:
        width, height, layers = _resource_geometry(cap)
        names = _name_digests(net, deadline)
        if not names:
            raise ValueError("net file has no net names")
        _check_deadline(deadline)
    except (OSError, ValueError, StopIteration) as error:
        raise _CaseInputError(str(error)) from error

    sizes = (width, height, len(layers)) * 2
    fields = _grid_fields(sizes)
    other = re.compile(rb"^(?!" + fields + rb"(?=\n|\Z))[^\n]*(?:\n|\Z)", re.MULTILINE)
    segment = re.compile(fields)
    blank = re.compile(_INLINE_SPACE + b"*+")
    line_no, current, opened = 0, None, False

    def issue(line, rule):
        return dict(output_line=line_no, net=current.decode("utf-8", "replace") if current else None,
                    segment=line[:200].decode("utf-8", "replace"), rule=rule)

    def syntax(line):
        nonlocal current, opened
        if current is None:
            if not line.strip():
                return None
            name = hashlib.blake2b(line, digest_size=16).digest()
            if name not in names:
                return issue(line, "expected an unused input net name exactly as written in the net file")
            names.remove(name)
            current = line
        elif not opened:
            if line != b"(":
                return issue(line, "expected '(' on its own line")
            opened = True
        elif line == b")":
            current, opened = None, False
        else:
            return issue(line, _segment_rule(line, sizes) or "expected a segment line or ')'")
        return None

    def scan(block):
        nonlocal line_no
        cursor = 0
        for match in other.finditer(block):
            start, end = match.span()
            if start == end:
                break  # No empty line follows the last LF.
            if start != cursor:
                if not opened:
                    line_no += 1
                    return issue(block[cursor:block.find(b"\n", cursor, start)][:200],
                                 "segment must be inside a net block")
                line_no += block.count(b"\n", cursor, start)
            line_no += 1
            defect = syntax(match.group().removesuffix(b"\n"))
            if defect is not None:
                return defect
            cursor = end
        if cursor != len(block):
            if not opened:
                line_no += 1
                return issue(block[cursor:cursor + 200].split(b"\n", 1)[0],
                             "segment must be inside a net block")
            line_no += block.count(b"\n", cursor) + (not block.endswith(b"\n"))
        return None

    with Path(output).open("rb") as stream:
        if not os.fstat(stream.fileno()).st_size:
            return None  # The evaluator will report the missing nets.
        with mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as route:
            start = 0
            while start < len(route):
                _check_deadline(deadline)
                end = min(start + chunk_bytes, len(route))
                if end < len(route):
                    newline = route.rfind(b"\n", start, end)
                    if newline < 0:
                        newline = route.find(b"\n", end)
                    end = newline + 1 if newline >= 0 else len(route)
                if end - start > _CHUNK_BYTES:
                    # Validate a long segment or blank in place instead of copying the line.
                    line_no += 1
                    line_end = end - (route[end - 1] == 10)
                    if opened:
                        pattern, rule = segment, "expected a segment with six in-grid integers"
                    elif current is None:
                        pattern, rule = blank, "expected a net name or a blank line"
                    else:
                        return issue(route[start:start + 200], "expected '(' on its own line")
                    if not pattern.fullmatch(route, start, line_end):
                        return issue(route[start:start + 200], rule)
                else:
                    defect = scan(route[start:end])
                    if defect is not None:
                        return defect
                start = end
            _check_deadline(deadline)

    if current is not None:
        line_no += 1
        return issue(b"", "net block ends without ')'")

    return None


def _first_geometry_violation(cap, net, output, deadline=None):
    width, height, layers = _resource_geometry(cap)
    with Path(net).open(newline="\n") as stream:
        nets = {line.removesuffix("\n") for line in stream
                if line.removesuffix("\n") and "(" not in line and ")" not in line}
    net_name = None
    opened = False
    with Path(output).open(newline="\n") as stream:
        for line_no, line in enumerate(stream, 1):
            if line_no & 0xffff == 1:
                _check_deadline(deadline)
            line = line.removesuffix("\n")
            if net_name is None and line in nets:
                net_name = line
                continue
            if net_name is not None and not opened and line == "(":
                opened = True
                continue
            if opened and line == ")":
                net_name, opened = None, False
                continue
            if not opened:
                return None
            values = _segment_values(line)
            if values is None:
                return None
            xl, yl, zl, xh, yh, zh = values
            if not (0 <= xl < width and 0 <= xh < width and 0 <= yl < height and
                    0 <= yh < height and 0 <= zl < len(layers) and
                    0 <= zh < len(layers) and max(xl, xh, yl, yh, zl, zh) <= _INT32_MAX):
                return None
            name, direction = layers[zl]
            if zl != zh:
                if xl == xh and yl == yh:
                    continue
                rule = "via must keep x and y fixed"
            elif direction == 0 and (xh <= xl or yh != yl):
                rule = "horizontal layer requires increasing x and fixed y"
            elif direction == 1 and (yh <= yl or xh != xl):
                rule = "vertical layer requires increasing y and fixed x"
            elif direction is None:
                rule = "wire lies on a non-routing layer"
            else:
                continue
            return dict(output_line=line_no, net=net_name, segment=line.strip()[:200], layer=zl,
                        layer_name=name, layer_direction=direction, rule=rule)
    return None


def _control_routing(cap, net):
    """The first net of the net file with one via at the origin, from layer 1 to layer 2.

    The least a routing can be and still touch the grid the way any submitted segment does. (With no routing at
    all the evaluator prints a total even on a resource file it cannot index: measured.) The name line is read as
    the evaluator reads it, as a nonempty line with no parenthesis.
    """
    width, height, layers = _resource_geometry(cap)
    if len(layers) < 3:
        raise ValueError(f"{len(layers)} layers: no via to stack")
    with Path(net).open("rb") as stream:
        for line in stream:
            if b"(" in line or b")" in line:
                continue
            name = line[:-1] if line[-1:] == b"\n" else line
            if name:
                return name + b"\n(\n0 0 1 0 0 2\n)\n"
    raise ValueError("the net file names no net")


def _control(cap, net, budget):
    """The same evaluator on the same case, on a routing the adapter writes itself, in a directory of its own."""
    try:
        routing = _control_routing(cap, net)
    except (OSError, ValueError, StopIteration) as error:       # the case's own files are the harness's
        return "no verdict", f"could not be run, its routing could not be written: {error}"
    with tempfile.TemporaryDirectory(prefix="ispd2024-control-") as folder:
        routed = Path(folder) / "PR_output"
        routed.write_bytes(routing)
        with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
            try:
                process = subprocess.Popen([EVALUATOR, cap, net, routed], stdout=out, stderr=err)
            except OSError as error:
                return "spawn", f"could not be started: {error}"
            try:
                process.wait(timeout=budget)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
                return "timeout", f"did not finish within its {budget} s"
            except OSError as error:
                return "spawn", f"could not be waited for: {error}"
            out.seek(0)
            err.seek(0)
            text = out.read().decode("utf-8", "replace") + err.read().decode("utf-8", "replace")
    if process.returncode != 1:           # the official main() returns C++ true after printing every score
        return "no verdict", (f"ended with exit status {process.returncode} without a verdict: "
                              f"{text.strip()[-400:]}")
    verdict = classify(text)
    if verdict["status"] == "SCORE_FAILED":
        return "no verdict", f"ended without a verdict: {verdict['detail']['reason']}"
    return verdict


def score(case, output_dir, spec):
    cap, net = case["input_cap"], case["input_net"]
    output = Path(output_dir) / spec["run"]["entry_output"]
    for path in (cap, net):
        if not Path(path).is_file():
            return dict(status="JUDGE_ERROR", objective=None, legal=None,
                        spec_constraint_valid=None, detail=f"missing input: {path}")
    try:
        mode = output.lstat().st_mode
    except FileNotFoundError:
        mode = None
    except PermissionError as error:
        return dict(status="INVALID", objective=None, legal=False, spec_constraint_valid=False,
                    detail=dict(reason=f"cannot read PR_output: {error}"))
    if mode is None:
        return dict(status="NO_OUTPUT", objective=None, legal=False,
                    spec_constraint_valid=None, detail="submission wrote no PR_output")
    if not stat.S_ISREG(mode):
        return dict(status="INVALID", objective=None, legal=False, spec_constraint_valid=False,
                    detail=dict(reason="PR_output must be a regular file"))
    judge_timeout = case.get("judge_time_s", spec.get("limits", {}).get("judge_time_s"))
    if judge_timeout is not None and (type(judge_timeout) is not int or judge_timeout <= 0):
        return dict(status="JUDGE_ERROR", objective=None, legal=None,
                    spec_constraint_valid=None, detail="invalid evaluator deadline")
    deadline = None if judge_timeout is None else time.monotonic() + judge_timeout
    timed_out = False
    check_timed_out = False
    check_failure = None
    defect = None
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        try:
            process = subprocess.Popen([EVALUATOR, cap, net, output], stdout=out, stderr=err)
        except OSError as error:
            return dict(status="JUDGE_ERROR", objective=None, legal=None,
                        spec_constraint_valid=None, detail=str(error))
        # Check the routing in parallel with the evaluator. A failed check cannot
        # silently pass the output through to the evaluator's verdict.
        try:
            defect = segment_defect(cap, net, output, deadline=deadline)
        except _CaseInputError as error:
            status = "JUDGE_TIMEOUT" if isinstance(error.__cause__, TimeoutError) else "JUDGE_ERROR"
            check_failure = dict(status=status, objective=None, legal=None, spec_constraint_valid=None,
                                 detail=f"cannot prepare case inputs for routing check: {error}")
        except TimeoutError:
            check_timed_out = True
        except (FileNotFoundError, PermissionError) as error:
            check_failure = dict(status="INVALID", objective=None, legal=False, spec_constraint_valid=False,
                                 detail=dict(reason=f"cannot read PR_output: {error}"))
        except Exception as error:
            check_failure = dict(status="JUDGE_ERROR", objective=None, legal=None, spec_constraint_valid=None,
                                 detail=f"routing check failed: {type(error).__name__}: {error}")
        if defect is not None or check_failure is not None or check_timed_out:
            process.kill()
        try:
            process.wait(timeout=None if deadline is None else max(0.0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
            timed_out = True
        except OSError as error:
            return dict(status="JUDGE_ERROR", objective=None, legal=None,
                        spec_constraint_valid=None, detail=str(error))
        if check_failure is not None:
            return check_failure
        if defect is not None:
            return dict(status="INVALID", objective=None, legal=False, spec_constraint_valid=False,
                        detail=dict(geometry=defect,
                                    reason="invalid routing file; see geometry"))
        out.seek(0)
        err.seek(0)
        stdout = out.read().decode("utf-8", "replace")
        stderr = err.read().decode("utf-8", "replace")
    text = stdout + stderr
    if check_timed_out:
        timed_out = True
        failure = f"the routing check did not finish within its {judge_timeout} s on the submission's routing"
        before = dict(status="JUDGE_TIMEOUT", objective=None, legal=None, spec_constraint_valid=None, detail=failure)
    elif process.returncode == 1:
        before = classify(text)
        if before["status"] != "SCORE_FAILED":
            return before
        failure = f"the evaluator gave no usable verdict on the submission's routing: {before['detail']['reason']}"
    elif timed_out:
        before = dict(status="JUDGE_TIMEOUT", objective=None, legal=None,
                      spec_constraint_valid=None, detail=f"evaluator exceeded {judge_timeout} s")
        failure = f"the evaluator did not finish within its {judge_timeout} s on the submission's routing"
    else:
        assertion = _ASSERTION.search(stderr)
        if process.returncode == -signal.SIGABRT and assertion:
            try:
                violation = _first_geometry_violation(cap, net, output, deadline)
            except (OSError, ValueError, StopIteration):
                violation = None
            if violation:
                violation["assertion_line"] = int(assertion[1])
                return dict(status="INVALID", objective=None, legal=False, spec_constraint_valid=False,
                            detail=dict(evaluator_exit=process.returncode, geometry=violation))
        before = dict(status="SCORE_FAILED", objective=None, legal=None, spec_constraint_valid=None,
                      detail=dict(evaluator_exit=process.returncode, stderr=stderr[-2000:],
                                  reason="evaluator exited without an attributable geometry violation"))
        failure = (f"the evaluator ended with exit status {process.returncode} without a verdict on the "
                   f"submission's routing")
    control = _control(cap, net, judge_timeout)
    if isinstance(control, dict):
        return dict(status="INVALID", objective=None, legal=False, spec_constraint_valid=False,
                    detail=dict(evaluator_exit=process.returncode, evaluator_output=text.strip()[-2000:],
                                stage="evaluation",
                                reason=failure + "; the same evaluator on a routing of one via for this case gives "
                                       f"its verdict: {control['detail']['reason']}"))
    # The evaluator fails there as well: the harness's, never charged. The verdict is the one this path gave
    # before -- `JUDGE_TIMEOUT` when the control did not finish in its budget -- with both failures in the detail.
    what, why = control
    said = before["detail"] if isinstance(before["detail"], str) else before["detail"]["reason"]
    again = f"; the same evaluator on a routing of one via for this case {why}"
    if what == "timeout":
        return dict(status="JUDGE_TIMEOUT", objective=None, legal=None,
                    spec_constraint_valid=None, detail=f"{said if timed_out else failure}{again}")
    if isinstance(before["detail"], str):
        return dict(before, detail=said + again)
    return dict(before, detail=dict(before["detail"], reason=said + again))
