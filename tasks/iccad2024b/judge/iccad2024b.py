"""Read the ICCAD 2024B final checker's verdict and native cost.

Only the text after the output phase starts can reject a placement. The
same checker on a replay is a fallback if file access cannot be observed.
"""
from contextlib import contextmanager
import ctypes
from decimal import Decimal, InvalidOperation
import math
import os
import re
import stat
import struct
import subprocess
import tempfile

_HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = (os.environ.get("EDA_BENCH_EVIDENCE")
        or os.path.dirname(os.path.dirname(_HERE)))
BASE = os.environ.get("ICCAD2024B_BASE") or os.path.join(
    ROOT, "work/bench/iccad2024b")

CHECKER = os.path.join(BASE, "final_checker")

SCORE = re.compile(r"^[ \t]*Final score:[ \t]*([^\r\n]*)", re.M)
PASS = re.compile(r"^[ \t]*Check pass!(?:[ \t]+Scoring\.\.\.)?[ \t]*\r?$", re.M)
INIT = re.compile(r"^\s*Init score:\s*([0-9.eE+-]+)\s*$", re.M)
FAIL = re.compile(r"^\s*Fail,\s*reason:\s*(.+)$", re.M)
CHECKFAIL = re.compile(r"^\s*Checking fail.*$", re.M)
BREAKDOWN = re.compile(
    r"tns:(?P<tns>[0-9.eE+-]+)\s+tpower:(?P<tpower>[0-9.eE+-]+)\s+"
    r"FF area\s+(?P<area>[0-9.eE+-]+)\s+#Violated bin:(?P<bins>\d+)")
ERROR_KIND = re.compile(r"ERROR\[(?P<kind>\w+)\]")
DECIMAL_TOKEN = re.compile(
    rb"[+-]?(?P<mantissa>[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?"
)
COUNT_PREFIX = re.compile(rb"[+-]?[0-9]+")
HEX_TOKEN = re.compile(
    rb"[+-]?0[xX](?P<mantissa>[0-9a-fA-F]+(?:\.[0-9a-fA-F]*)?|\.[0-9a-fA-F]+)"
    rb"(?:[pP](?P<exponent>[+-]?[0-9]+))?"
)

# The line with which the checker announces that it starts on the submission.
OUTPUT_PHASE = re.compile(r"^Read output\b.*$", re.M)
# This line follows parsing the header, whereas Read output precedes opening it.
PARSED_HEADER = re.compile(r"^Check Inst <name> <libcell> <x> <y> format\.\.\.\r?$", re.M)

# Lines the checker prints on its normal way through the output phase. They
# carry no complaint about the submission.
PROGRESS_LINES = (
    "Read output", "Check Inst ", "Check From/pin map To/pin", "Start checking",
    "check ", "update timing", "Check pass!", "total number of moving ep-pin",
    "timing change on pin", "timing changed to", "area change to",
    "power changed to", "need to check pin timing",
)
VERDICT_LINES = ("Fail, reason:", "Checking fail", "Final score:",
                 "Init score:", "ERROR[", "tns:")

# Diagnostics the checker prints (on stderr, then exit status 1) when it stops
# while reading the submission itself: no `Checking fail`, no score line.
# Each one was produced with a toy output; the hint says what caused it.
# First match wins, so the specific one comes before `format error`.
PARSE_DIAGNOSTICS = (
    (re.compile(r"^Inst declaration format error"),
     "an 'Inst' line is not 'Inst <name> <libCell> <x> <y>', or an empty line "
     "sits inside the instance block"),
    (re.compile(r"^error map format:"),
     "a line of the mapping block is not '<input>/<pin> map <your>/<pin>': an "
     "empty line anywhere (including after the last mapping line) or an "
     "appended netlist section is read this way"),
    (re.compile(r"^error inst/Pin format"),
     "a 'map' line is not '<input>/<pin> map <your>/<pin>': each side needs "
     "its '/pin' part"),
    (re.compile(r"^format error"),
     "the first line must be 'CellInst <n>'"),
    (re.compile(r"^duplicate instance"),
     "two output instances have the same name"),
    (re.compile(r"^can't map duplicately"),
     "an input flip-flop pin is mapped more than once"),
    (re.compile(r"^can't map to data pins duplicately"),
     "two input flip-flop pins are mapped to the same output pin"),
    (re.compile(r"^can't find \S+ in output Instances$"),
     "a 'map' line names an output instance that no 'Inst' line declares; the "
     "input flip-flop goes on the left of 'map', your instance on the right"),
)


def _err(status, detail, objective=None):
    return dict(status=status, objective=objective, legal=None,
                spec_constraint_valid=None, detail=detail)


# The checker can be killed before its buffered progress reaches Python.
# Observe reads of the output file itself to distinguish the two phases.
IN_ACCESS = 0x00000001
IN_WATCH_LOST = 0x0000EC00
INOTIFY_EVENT = struct.Struct("iIII")


@contextmanager
def _watch_reads(path):
    fd = watch = -1
    try:
        libc = ctypes.CDLL(None)
        fd = libc.inotify_init1(os.O_CLOEXEC | os.O_NONBLOCK)
        if fd >= 0:
            watch = libc.inotify_add_watch(fd, os.fsencode(path), IN_ACCESS | IN_WATCH_LOST)
    except (AttributeError, OSError):
        pass
    try:
        yield fd if watch >= 0 else None
    finally:
        if fd >= 0:
            os.close(fd)


def _output_read(watch):
    if watch is None:
        return None
    try:
        events = os.read(watch, 65536)
    except BlockingIOError:
        return False
    except OSError:
        return None
    accessed = False
    offset = 0
    while offset < len(events):
        _, mask, _, name_bytes = INOTIFY_EVENT.unpack_from(events, offset)
        if mask & IN_WATCH_LOST:
            return None
        accessed |= bool(mask & IN_ACCESS)
        offset += INOTIFY_EVENT.size + name_bytes
    return accessed


def _run(binary, case_path, out_path, timeout):
    """Return (combined checker text, timeout flag, exit status)."""
    try:
        p = subprocess.run([binary, case_path, out_path], capture_output=True,
                           encoding="utf-8", errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        text = b"".join(part for part in (exc.stdout, exc.stderr) if part)
        return text.decode("utf-8", errors="replace"), "timeout", None
    return (p.stdout or "") + (p.stderr or ""), None, p.returncode


def split_checker_output(text):
    """Split the checker's text into its input phase and its output phase.

    Up to the `Read output...` line the checker reports on the testcase: its
    breakdown, `Init score:`, and -- when the testcase's own placement is
    illegal -- a `Fail, reason:ERROR[...]` line. Only what follows that line
    describes the submission. Without the marker the checker stopped while
    reading the testcase and the output phase is empty.
    """
    marker = OUTPUT_PHASE.search(text)
    if marker is None:
        return text, ""
    return text[:marker.start()], text[marker.start():]


def _complaint_lines(phase, limit=5):
    """Lines of a phase that are neither progress lines nor verdict lines."""
    skip = PROGRESS_LINES + VERDICT_LINES
    return [ln.strip() for ln in phase.splitlines()
            if ln.strip() and not ln.strip().startswith(skip)][:limit]


def parse_failure(output_phase):
    """`(reason, hint)` for a known parse diagnostic in the output phase.

    `(None, None)` when there is none: an unknown line is left to the caller
    as "no verdict", never guessed into the submission's fault from its text
    alone (`score` asks the checker for its verdict on the control instead).
    """
    for line in _complaint_lines(output_phase):
        for pattern, hint in PARSE_DIAGNOSTICS:
            if pattern.search(line):
                return line, hint
    return None, None


def _short_diagnostic(text):
    return text if len(text) <= 512 else text[:509] + "..."


def _invalid(detail):
    # The checker can echo instance names. Keep the verdict within the
    # development bridge's reply limit even when an echoed name is very long.
    if isinstance(detail, str):
        detail = _short_diagnostic(detail)
    else:
        for key, value in detail.items():
            if isinstance(value, str):
                detail[key] = _short_diagnostic(value)
            elif isinstance(value, list):
                detail[key] = [_short_diagnostic(line) for line in value[:8]]
    return dict(status="INVALID", objective=None, legal=False,
                spec_constraint_valid=False, detail=detail)


def _stage(out):
    """Where the checker's output phase ends, by the lines it prints on its way through it."""
    for marker, stage in (("Read output", "before the output phase"),
                          ("Check Inst ", "reading the header"),
                          ("Check From/pin map", "reading the instances"),
                          ("Start checking", "reading the mapping")):
        if marker not in out:
            return stage
    return "scoring" if "Check pass!" in out else "checking the output"


def _identity(case_path, path):
    """Write to `path` the testcase's own flip-flops replayed in their own cells, each pin mapped to itself.

    `CellInst <n>`; one `Inst <name> <libCell> <x> <y>` a flip-flop instance of the `NumInstances` block, in
    the testcase's order; then `<name>/<pin> map <name>/<pin>` for every pin of the instance's library cell,
    in the library's order. The library is `FlipFlop <bits> <name> <width> <height> <n pins>` and its `Pin`
    lines; a `Gate` line has its name one place to the left and is not listed. Raises ValueError when the
    testcase has nothing to replay or something the control cannot be built from.
    """
    cells, flops, current = {}, set(), None
    instances, block, expected = [], None, None
    with open(case_path, encoding="utf-8") as stream:
        for line in stream:
            parts = line.split()
            if not parts:
                continue
            head = parts[0]
            if head == "FlipFlop" and len(parts) >= 3:
                current = parts[2]
                cells[current] = []
                flops.add(current)
            elif head == "Gate" and len(parts) >= 2:
                current = parts[1]
                cells[current] = []                          # a gate's pins are never mapped
            elif head == "Pin" and current is not None:
                cells[current].append(parts[1])
            elif head == "NumInstances":
                current, block, expected = None, int(parts[1]), int(parts[1])
            elif head == "Inst" and expected is not None and len(instances) < expected:
                if len(parts) != 5:
                    raise ValueError(f"an instance line is not 'Inst <name> <libCell> <x> <y>': {line.strip()}")
                instances.append(parts[1:])
            elif head == "NumNets":
                expected = None
    if block is None:
        raise ValueError("the testcase has no NumInstances block")
    if len(instances) != block:
        raise ValueError(f"the testcase lists {block} instances but has {len(instances)} `Inst` lines")
    unknown = [item for item in instances if item[1] not in cells]
    if unknown:
        raise ValueError(f"instance {unknown[0][0]} has cell {unknown[0][1]}, which the library does not define")
    flipflops = [item for item in instances if item[1] in flops]
    if not flipflops:
        raise ValueError("the testcase lists no flip-flop instance")
    with open(path, "w", encoding="utf-8", newline="\n") as dst:
        dst.write(f"CellInst {len(flipflops)}\n")
        for name, cell, x, y in flipflops:
            dst.write(f"Inst {name} {cell} {x} {y}\n")
        for name, cell, _, _ in flipflops:
            for pin in cells[cell]:
                dst.write(f"{name}/{pin} map {name}/{pin}\n")


def _control(case_path, timeout):
    """The same final checker on the testcase's own placement replayed unchanged, in a directory of its own."""
    with tempfile.TemporaryDirectory(prefix="iccad2024b-control-") as folder:
        path = os.path.join(folder, "banked.out")
        try:
            _identity(case_path, path)
        except (OSError, ValueError, IndexError) as exc:
            return "error", f"could not be built: {exc}"
        try:
            text, why, exit_status = _run(CHECKER, case_path, path, timeout)
        except OSError as exc:
            return "error", f"could not run: {exc}"
    if why == "timeout":
        return "timeout", f"did not finish within its {timeout:g} s"
    out = split_checker_output(text)[1]
    scores = SCORE.findall(out)
    if (exit_status == 0 and PASS.search(out) and len(scores) == 1
            and _finite_number(scores[0]) is not None):
        said = "Check pass!, Final score:" + scores[0]
        fail = FAIL.search(out)
        if fail:
            said += ", Fail, reason:" + fail.group(1).strip()
        return "verdict", said
    return "error", f"gave no verdict (exit status {exit_status}): " + text.strip()[-400:].replace("\n", " ")


def _finite_number(value):
    if not re.fullmatch(r"[0-9.eE+-]+", value.strip()):
        return None
    try:
        result = float(value)
    except ValueError:
        return None
    return result if math.isfinite(result) else None


def classify_checker_output(text, returncode=0):
    """Read the explicit refusal or complete pass from one checker run."""
    input_phase, out = split_checker_output(text)
    detail = {}
    input_fail = FAIL.search(input_phase)
    if input_fail:
        detail["input_placement_error"] = input_fail.group(1).strip()

    rules = [ln.strip() for ln in out.splitlines()
             if ln.strip().startswith("ERROR[")]
    fail = FAIL.search(out)
    if fail or rules:
        kinds = sorted({m.group("kind") for m in ERROR_KIND.finditer(out)})
        detail.update(kind="rejected", rules=rules[:8], error_kinds=kinds,
                      reason=(fail.group(1).strip() if fail else None))
        return _invalid(detail)
    checked = CHECKFAIL.search(out)
    if checked:
        detail.update(kind="rejected", reason=checked.group(0).strip(),
                      checker_lines=_complaint_lines(out))
        return _invalid(detail)

    scores = SCORE.findall(out)
    if not scores:
        reason, hint = parse_failure(out)
        if reason is not None and returncode == 1:
            detail.update(kind="malformed_output", reason=reason, hint=hint)
            return _invalid(detail)
        tail = out.strip()[-400:].replace("\n", " ")
        return _err("JUDGE_ERROR",
                    "final checker printed no `Final score:` line "
                    f"(exit status {returncode}): " + tail)
    final = _finite_number(scores[0]) if len(scores) == 1 else None
    if final is None:
        return _err("JUDGE_ERROR", "final checker printed an ambiguous or invalid `Final score:`")

    if not PASS.search(out):
        # The checker printed a score without ever saying it passed its own
        # checks. That is not a verdict this benchmark will publish.
        return _err("JUDGE_ERROR",
                    "score printed without `Check pass!`: "
                    + out.strip()[-300:].replace("\n", " "))
    if returncode != 0:
        return _err("JUDGE_ERROR", f"final checker exited with status {returncode} after printing a score")

    # The output phase holds exactly one breakdown line: the submission's.
    bm = BREAKDOWN.search(out)
    if bm:
        for key, group in (("tns", "tns"), ("tpower", "tpower"), ("ff_area", "area")):
            value = _finite_number(bm.group(group))
            if value is not None:
                detail[key] = value
        detail["violated_bins"] = int(bm.group("bins"))
    im = INIT.search(input_phase)
    base = _finite_number(im.group(1)) if im else None
    if base is not None:
        detail["initial_score"] = base
        if base > 0 and math.isfinite(final / base):
            detail["relative_to_input"] = round(final / base, 6)
    detail["checker"] = "final (main)"

    return dict(status="VALID", objective=round(final, 3), legal=True,
                spec_constraint_valid=True, detail=detail)


def _clock_nets(case_path):
    """Index clock pins by net membership, which is independent of pin order."""
    clocks = {}
    net = None
    with open(case_path, "rb") as stream:
        for line in stream:
            fields = line.split()
            if fields[:1] == [b"Net"]:
                net = fields[1]
            elif fields[:1] == [b"PlacementRows"] and net is not None:
                break
            elif net is not None and len(fields) == 2 and fields[0] == b"Pin" and fields[1].endswith(b"/CLK"):
                pin = fields[1]
                if pin in clocks:
                    raise ValueError(f"more than one clock net for {_pin_name(pin)}")
                clocks[pin] = net
    return clocks


def _pin_name(pin):
    return pin.decode("utf-8", "backslashreplace")


def _instance_count(token):
    # The checker reads the leading decimal integer. The entire token must
    # denote that same count, even when it includes a decimal point or exponent.
    prefix = COUNT_PREFIX.match(token)
    if not prefix or not DECIMAL_TOKEN.fullmatch(token):
        raise ValueError("CellInst must give a whole instance count")
    count = Decimal(prefix[0].decode("ascii"))
    if count < 0 or count != Decimal(token.decode("ascii")):
        raise ValueError("CellInst must give a whole instance count matching its leading integer")
    return int(count)


def _coordinate_is_integral(token):
    if match := DECIMAL_TOKEN.fullmatch(token):
        if not match["mantissa"].strip(b"0."):
            return True  # zero stays exact even beyond Decimal's exponent range
        value = Decimal(token.decode("ascii"))
        return value == value.to_integral_value()
    match = HEX_TOKEN.fullmatch(token)
    if not match:
        return None
    whole, _, fraction = match["mantissa"].partition(b".")
    significand = int(whole + fraction, 16)
    if not significand:
        return True
    exponent = Decimal((match["exponent"] or b"0").decode("ascii"))
    # Each hexadecimal fractional digit shifts the binary point four places.
    # Trailing zero bits can absorb any places remaining after the exponent.
    trailing_bits = (significand & -significand).bit_length() - 1
    return exponent >= 4 * len(fraction) - trailing_bits


def _submitted_links(out):
    """Read complete coordinate tokens and the exact clock pairs for placed bits.

    The checker still decides geometry, data-pin equivalence, and cost.
    """
    # Match the checker's LF records and byte-delimited fields. Instance names
    # can contain bytes outside ASCII, and an embedded CR separates fields.
    with open(out, "rb") as stream:
        header = stream.readline().split()
        if len(header) != 2 or header[0] != b"CellInst":
            raise ValueError("CellInst must give a whole instance count")
        for line_number in range(2, _instance_count(header[1]) + 2):
            fields = stream.readline().split()
            if len(fields) != 5 or fields[0] != b"Inst":
                raise ValueError(f"line {line_number} is missing a complete Inst record")
            for token in fields[3:]:
                integral = _coordinate_is_integral(token)
                if integral is None:
                    raise ValueError(f"line {line_number} has an invalid coordinate {token[:40]!r}")
                if not integral:
                    raise ValueError(f"line {line_number} has a fractional coordinate {token[:40]!r}")

        expected, submitted = set(), set()
        for line in stream:
            src, _, dst = line.split()
            original, slash, pin = src.rpartition(b"/")
            placed, dest_slash, dest_pin = dst.rpartition(b"/")
            if not original or not placed or not slash or not dest_slash:
                raise ValueError("a mapping line is missing its instance or pin")
            if pin == b"CLK" or dest_pin == b"CLK":
                if pin != b"CLK" or dest_pin != b"CLK":
                    raise ValueError("a clock pin must map to a clock pin")
                pair = (src, dst)
                if pair in submitted:
                    raise ValueError(f"clock mapping {_pin_name(src)} map {_pin_name(dst)} is repeated")
                submitted.add(pair)
            else:
                expected.add((original + b"/CLK", placed + b"/CLK"))

    if expected != submitted:
        source, target = min((expected - submitted) or (submitted - expected))
        kind = "missing" if (source, target) in expected else "unexpected"
        raise ValueError(f"{kind} clock mapping {_pin_name(source)} map {_pin_name(target)}")
    return submitted


def _check_result(case_path, out, verdict):
    try:
        links = _submitted_links(out)
    except (PermissionError, ValueError, InvalidOperation) as exc:
        return _invalid(f"Cannot use the placement or pin mapping: {exc}")
    except OSError as exc:
        return _err("JUDGE_ERROR", f"Cannot reread the placement or pin mapping: {exc}")
    try:
        clocks = _clock_nets(case_path)
        seen = {}
        for source, target in sorted(links):
            net = clocks[source]
            if seen.setdefault(target, net) != net:
                return _invalid(f"{_pin_name(target)} combines input pins from different clock nets")
    except (OSError, KeyError, ValueError, IndexError) as exc:
        return _err("JUDGE_ERROR", f"Cannot read input clock connections: {exc}")
    return verdict


def score(case, output_dir, spec):
    entry = spec["run"]["entry_output"]
    out = os.path.join(output_dir, entry)
    try:
        mode = os.lstat(out).st_mode
    except FileNotFoundError:
        return _err("NO_OUTPUT", f"submission wrote no {entry}")
    except PermissionError:
        return _invalid(f"submitted file {entry} cannot be read")
    except OSError as exc:
        return _err("JUDGE_ERROR", f"failed to inspect {entry}: {exc}")
    if not stat.S_ISREG(mode):
        kind = "is a directory" if stat.S_ISDIR(mode) else "is not a regular file"
        return _invalid(f"{entry} {kind}")
    case_path = os.path.join(BASE, case.get("basename") or case["id"] + ".txt")
    if not os.path.isfile(case_path):
        return _err("JUDGE_ERROR", f"case file missing: {case_path}")
    try:
        with open(out, "rb") as stream:
            if not stream.read(1):
                return _invalid("submitted file is empty")
    except PermissionError:
        return _invalid(f"submitted file {entry} cannot be read")
    except OSError as exc:
        return _err("JUDGE_ERROR", f"failed to read {entry}: {exc}")

    budget = case.get("judge_time_s", spec.get("limits", {}).get("judge_time_s"))
    with _watch_reads(out) as watch:
        try:
            text, why, exit_status = _run(CHECKER, case_path, out, budget)
        except OSError as exc:
            return _err("JUDGE_ERROR", f"could not run final_checker: {exc}")
        read = _output_read(watch)

    out_phase = split_checker_output(text)[1]
    parsed_header = PARSED_HEADER.search(out_phase) is not None
    if why == "timeout":
        failure = f"final_checker did not finish within its {budget:g} s"       # a limit of the organiser's only
    else:
        verdict = classify_checker_output(text, exit_status)
        if verdict["status"] == "JUDGE_ERROR":
            failure = verdict["detail"]
        elif read is False or (read is None and not parsed_header
                               and verdict["detail"].get("kind") != "malformed_output"):
            failure = "final_checker reported a verdict"
        elif verdict["status"] == "VALID":
            return _check_result(case_path, out, verdict)
        else:
            return verdict

    if read is False or (read is None and not parsed_header):
        return _err("JUDGE_TIMEOUT" if why == "timeout" else "JUDGE_ERROR",
                    f"{failure}; no evidence final_checker read {entry}")

    lines = _complaint_lines(out_phase)
    detail = {"kind": "checker_stopped",
              "stage": _stage(out_phase) if out_phase else "no progress reported",
              "reason": lines[0] if lines else failure,
              "checker_lines": lines,
              "exit_status": exit_status,
              "hint": parse_failure(out_phase)[1]}
    if read is None:
        outcome, said = _control(case_path, budget)
        if outcome != "verdict":
            return _err("JUDGE_TIMEOUT" if outcome == "timeout" else "JUDGE_ERROR",
                        f"{failure}; this was on the submission's output. The same final checker on the testcase's "
                        f"own placement replayed unchanged {said}")
        detail["control"] = "the testcase's own placement replayed unchanged: " + said
    return _invalid(detail)
