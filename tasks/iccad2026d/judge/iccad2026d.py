"""Score ICCAD 2026 Problem D with the pinned contest evaluator.

The contest executable supplies timing and area for every design. The
contest's per-case weights are unpublished (organiser Q&A A1 and A6).
"""
from collections import namedtuple
from contextlib import contextmanager
import ctypes
import os
import re
import shutil
import signal
import stat
import struct
import subprocess
import tempfile

_HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = (os.environ.get("EDA_BENCH_EVIDENCE")
        or os.path.dirname(os.path.dirname(_HERE)))
BASE = os.environ.get("ICCAD26D_BASE") or os.path.join(ROOT, "work/bench/iccad2026d")
CHECKER = os.path.join(BASE, "checker")
TCLLIB = os.path.join(BASE, "libtcl9.0.so")

# Begin shared checker feedback (also shipped in the standalone devscore).
DECIMAL = r"[0-9]+(?:\.[0-9]+)?"
CORNER = re.compile(rf"^[ \t]*(SS|FF) *\| *(-?{DECIMAL}) *\| *(-?{DECIMAL}) *\| *([0-9]+)[ \t]*$", re.M)
ORI_AREA = re.compile(rf"^oriTotalBufArea\(#[0-9]+\) = ({DECIMAL})$", re.M)
NEW_AREA = re.compile(rf"^newTotalBufArea\(#[0-9]+\) = ({DECIMAL}) \(-?{DECIMAL}%\)$", re.M)
TIMING_HEADER = re.compile(r"^#+ Timing  Summary #+$", re.M)
ANY_ERROR = re.compile(r"^\[Error\][ \t]*(.*)$", re.M)
MODIFIED_PARSED = "Parsing modified_clk_tree.structure ..."
NODE_LINE = re.compile(r"^\s*\[(\w+)\]\s+(\w+)\s+\((\w+)\)(?:\s+\((\w+)\))?\s*$")
ABORT_UNKNOWN_CELL = re.compile(r'can\'t read "arr\((\w+)\)"')
ABORT_MISSING_LEVEL = re.compile(r'can\'t read "levelInfoArr\(([0-9]+)\)"')


def _err(status, detail):
    return dict(status=status, objective=None, legal=None,
                spec_constraint_valid=None, detail=detail)


def _invalid(detail):
    return dict(status="INVALID", objective=None, legal=False,
                spec_constraint_valid=False, detail=detail)


def _parse(text):
    """The submitted tree's two corner rows and two areas, after its header."""
    sections = TIMING_HEADER.split(text)
    if len(sections) != 2:
        return None
    body = sections[1]
    rows = CORNER.findall(body)
    areas = ORI_AREA.findall(body)
    new = NEW_AREA.findall(body)
    if len(rows) != 2 or {row[0] for row in rows} != {"SS", "FF"} or len(areas) != 1 or len(new) != 1:
        return None
    corners = {name.lower(): dict(wns=float(wns), tns=float(tns), nvp=int(nvp))
               for name, wns, tns, nvp in rows}
    return dict(**corners, ori_area=float(areas[0]), area=float(new[0]))


def _node_lines(lines):
    for number, line in enumerate(lines, start=1):
        match = NODE_LINE.fullmatch(line)
        if match:
            yield number, match


def tree_defect(message, lines):
    """Add a location when the Tcl diagnostic can be tied to a submitted row."""
    cell = ABORT_UNKNOWN_CELL.search(message)
    if cell:
        name = cell.group(1)
        for number, match in _node_lines(lines):
            if match.group(4) or match.group(3) != name:
                continue
            if name == "FIFO":
                return (f"line {number}: flip-flop {match.group(2)} is missing its second "
                        f"parenthesised token, `(SINK)` (checker: {message})")
            return (f"line {number}: buffer {match.group(2)} has cell type {name}, "
                    f"which is not in buf.lib (checker: {message})")
    if ABORT_MISSING_LEVEL.search(message):
        seen = {0}
        for number, match in _node_lines(lines):
            digits = match.group(1)
            if len(digits) > 10 or not digits.isascii() or not digits.isdecimal():
                continue
            current = int(digits)
            if current > 0 and current - 1 not in seen:
                return (f"line {number}: {match.group(2)} is at level {current} but no level "
                        f"{current - 1} node comes before it (checker: {message})")
            seen.add(current)
    return message


# The first progress line precedes the original tree's sort. The second comes
# after reading the modified tree. Observe access to the output separately.
IN_ACCESS = 0x00000001
IN_WATCH_LOST = 0x0000EC00  # delete, move, unmount, overflow, ignored
INOTIFY_EVENT = struct.Struct("iIII")
CheckerRun = namedtuple("CheckerRun", "text returncode problem read_output")


@contextmanager
def _watch_reads(path):
    fd = -1
    watch = -1
    if path is not None:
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
    for _, mask, _, _ in INOTIFY_EVENT.iter_unpack(events):
        if mask & IN_WATCH_LOST:
            return None
        accessed |= bool(mask & IN_ACCESS)
    return accessed


def _checker_environment(library):
    return dict(LC_ALL="C.UTF-8", LANG="C.UTF-8", LD_LIBRARY_PATH=os.path.dirname(library))


def _invoke(command, case_files, out_path, budget, library, observe):
    tree, buffers, ff, ss = case_files
    argv = [*command, tree, out_path, buffers, ff, ss]
    with _watch_reads(out_path if observe else None) as watch:
        try:
            result = subprocess.run(argv, capture_output=True, encoding="utf-8", errors="replace",
                                    timeout=budget, env=_checker_environment(library),
                                    cwd=os.path.dirname(out_path))
        except subprocess.TimeoutExpired as exc:
            text = ((exc.stdout or b"") + (exc.stderr or b"")).decode("utf-8", errors="replace")
            return CheckerRun(text, None, "timeout", _output_read(watch))
        except OSError as exc:
            return CheckerRun("", None, f"checker failed to start: {exc}", False)
        return CheckerRun((result.stdout or "") + (result.stderr or ""), result.returncode,
                          None, _output_read(watch))


def _measures(run, errors):
    if run.problem is None and run.returncode == 0 and not errors:
        metrics = _parse(run.text)
        if metrics and metrics["ori_area"] > 0:
            return metrics
    return None


def _failed_at_path(path, errors, text):
    return (f"{path} can not be found!" in errors
            or any(error.startswith((f"Syntax error!! ({path} line:",
                                     f"Found second ROOT! ({path} line:")) for error in errors)
            or any(line.startswith(f'couldn\'t open "{path}":') for line in text.splitlines()))


def _description(run, budget):
    if run.problem == "timeout":
        what = f"did not finish within its {budget} s judge budget"
    elif run.problem:
        return run.problem
    elif run.returncode < 0:
        try:
            name = f" ({signal.Signals(-run.returncode).name})"
        except ValueError:
            name = ""
        what = f"was killed by signal {-run.returncode}{name}"
    else:
        what = f"exited with status {run.returncode} without a clean, complete verdict"
    errors = ANY_ERROR.findall(run.text)
    if errors:
        return f"{what}; checker: {' | '.join(errors[:6])}"
    last = run.text.strip().rsplit("\n", 1)[-1]
    return f"{what}; last line printed: {last}" if last else what


def _control(command, files, budget, library):
    try:
        with tempfile.TemporaryDirectory(prefix="iccad2026d-control-") as folder:
            identity = os.path.join(folder, "modified_clk_tree.structure")
            shutil.copyfile(files[0], identity)
            run = _invoke(command, files, identity, budget, library, observe=False)
    except OSError as exc:
        return "JUDGE_ERROR", f"could not prepare or clean up the control: {exc}"
    errors = ANY_ERROR.findall(run.text)
    if _measures(run, errors):
        return None, "gave a clean timing result"
    return ("JUDGE_TIMEOUT" if run.problem == "timeout" else "JUDGE_ERROR",
            _description(run, budget))


def evaluate(case_dir, out, budget, command, library, checker):
    """Return (metrics, checker text, failure verdict). The control runs only on a failure path."""
    try:
        artifact = os.lstat(out)
    except FileNotFoundError:
        return None, "", _err("NO_OUTPUT", f"submission wrote no {os.path.basename(out)}")
    except PermissionError as exc:
        return None, "", _invalid(f"could not access submitted tree: {exc}")
    except OSError as exc:
        return None, "", _err("JUDGE_ERROR", f"could not stat submitted tree: {exc}")
    if not stat.S_ISREG(artifact.st_mode):
        return None, "", _invalid("submitted tree is a directory" if stat.S_ISDIR(artifact.st_mode)
                                  else "submitted tree is not a regular file")
    if artifact.st_size == 0:
        return None, "", _invalid("submitted tree file is empty")

    files = tuple(os.path.join(case_dir, name) for name in
                  ("clk_tree.structure", "buf.lib", "FF_delay.rpt", "SS_delay.rpt"))
    observe = True
    for path in (*files, checker, library):
        try:
            asset = os.stat(path)
            if not stat.S_ISREG(asset.st_mode):
                raise OSError("expected a regular file")
        except OSError as exc:
            kind = "case file" if path in files else "checker asset"
            return None, "", _err("JUDGE_ERROR", f"unavailable {kind} {path}: {exc}")
        if os.path.samestat(artifact, asset):
            observe = False  # Inode access would also include reads of the case or tools.

    run = _invoke(command, files, out, budget, library, observe)
    text = run.text
    errors = ANY_ERROR.findall(text)
    metrics = _measures(run, errors)
    if metrics:
        return metrics, text, None

    status = "JUDGE_TIMEOUT" if run.problem == "timeout" else "JUDGE_ERROR"
    what = _description(run, budget)
    if run.problem not in (None, "timeout") or any(_failed_at_path(p, errors, text) for p in files):
        return None, text, _err(status, what)

    output_error = _failed_at_path(out, errors, text)
    rejected = errors and run.problem is None and run.returncode == 0
    if run.problem is None and (output_error or (rejected and any(
            e == "FF count is different!" or e.startswith("All components within the '")
            for e in errors))):
        return None, text, _invalid(dict(kind="rejected" if rejected else "malformed", stage="checker",
                                         errors=errors[:6] or [what], exit_status=run.returncode))

    read_output = True if MODIFIED_PARSED in text.splitlines() else run.read_output
    if read_output is False:
        return None, text, _err(status, f"before reading the submitted tree: {what}")

    control_status, control = _control(command, files, budget, library)
    control = "the same checker on the input's own tree " + control
    if control_status or read_output is None:
        phase = "could not establish that the checker read the submitted tree; " if read_output is None else ""
        return None, text, _err(control_status or status, f"{phase}{what}; {control}")

    messages = errors[:6] if rejected else [what]
    kind = "rejected" if rejected else "unfinished"
    if run.returncode == 1 and not errors:
        last = text.strip().rsplit("\n", 1)[-1]
        if ABORT_UNKNOWN_CELL.search(last) or ABORT_MISSING_LEVEL.search(last):
            try:
                with open(out, encoding="utf-8", errors="replace") as lines:
                    messages = [tree_defect(last, lines)]
                    kind = "malformed"
            except OSError:
                pass
    return None, text, _invalid(dict(kind=kind, stage="checker", checker=what, control=control,
                                     errors=messages, exit_status=run.returncode))
ROOT_LINE = re.compile(r"Root:\s+ROOT_CLK\s*")


def _contracted_parents(path, originals=None):
    """Yield each original node and its closest original driver in this tree.

    Only the stated form of a line is read (the statement's section on the output file). Anything else raises
    `ValueError`, naming the line where there is one; `ancestry_verdict` decides what that means for each tree.
    """
    levels = {}
    seen = set()
    try:
        with open(path, encoding="utf-8") as lines:
            for number, line in enumerate(lines, start=1):
                line = line.rstrip("\n")
                if not line:
                    continue
                if not levels:
                    if not ROOT_LINE.fullmatch(line):
                        raise ValueError(f'line {number}: begin the file with "Root: ROOT_CLK"')
                    levels[0] = "ROOT_CLK"
                    seen.add("ROOT_CLK")
                    continue
                match = NODE_LINE.fullmatch(line)
                if not match:
                    raise ValueError(f'line {number}: write a buffer as "<indent>[<level>] <instance name> '
                                     '(<cell type>)" and a flip-flop as "<indent>[<level>] <instance name> (FIFO) '
                                     '(SINK)"; no other line')
                digits, name, cell, sink = match.groups()
                if not digits.isascii() or not digits.isdecimal() or digits.startswith("0"):
                    raise ValueError(f"line {number}: write the level as a positive decimal integer without leading "
                                     "zeros, `[1]`, `[2]` and so on")
                if len(digits) > 9:
                    raise ValueError(f"line {number}: level {digits} is larger than any this checker reads")
                # The checker reads a name, a cell type and a marker as word characters of any script; the statement asks
                # for ASCII letters, digits and underscores.
                if not all(word.isascii() for word in (name, cell, sink or "")):
                    raise ValueError(f"line {number}: write the instance name, the cell type and the marker with ASCII "
                                     "letters, digits and underscores")
                if name in seen:
                    raise ValueError(f"line {number}: instance name {name} appears twice; use distinct instance names")
                level = int(digits)
                if level - 1 not in levels or levels[level - 1] is None:
                    raise ValueError(f"line {number}: no node at level {level - 1} comes before this line")
                seen.add(name)
                parent = levels[level - 1]
                existing = originals is None or name in originals
                # Tcl retains entries at deeper levels, and only the submitted
                # parser writes flip-flops into the level table.
                if sink is None:
                    levels[level] = name if existing else parent
                elif originals is not None:
                    levels[level] = None
                if existing:
                    yield name, parent, number
    except UnicodeDecodeError:
        raise ValueError("the file is not UTF-8 text") from None
    if not levels:
        raise ValueError('line 1: begin the file with "Root: ROOT_CLK"')


def ancestry_verdict(case_dir, out):
    """Refuse a definite change to the relationships of original instances, and a submitted tree that is not in the
    stated form.

    Leading zeros in a level number can change how the parser associates
    a node with its parent. Reject ambiguous input at the offending
    line. The case's own tree is the benchmark's: when that cannot be read, it is a failure of the judge, and the case
    is left unscored.
    """
    try:
        originals = {name: parent for name, parent, _ in _contracted_parents(
            os.path.join(case_dir, "clk_tree.structure"))}
    except ValueError as exc:
        return _err("JUDGE_ERROR", f"the case's own tree could not be read for the original-ancestry check: {exc}")
    except OSError as exc:
        return _err("JUDGE_ERROR", f"could not read the case's own tree for the ancestry check: {exc}")
    mismatch = None
    matched_names = 0
    try:
        for name, parent, number in _contracted_parents(out, originals):
            matched_names += 1
            if mismatch is None and originals[name] != parent:
                mismatch = (name, originals[name], parent, number)
    except ValueError as exc:
        return _invalid(dict(kind="ancestry", stage="format", errors=[str(exc)]))
    except OSError as exc:
        return _err("JUDGE_ERROR", f"could not read the submitted tree for the ancestry check: {exc}")
    if mismatch and matched_names == len(originals):
        name, before, after, number = mismatch
        return _invalid(dict(kind="ancestry", stage="original ancestry", errors=[
            f"line {number}: the nearest original driver of {name} was {before}, now {after}"]))
    return None


def _parse_ori(text):
    """Metrics of the *original* tree, from the `Ori Timing Summary` block."""
    head = text.split("Timing  Summary")
    if len(head) < 2:
        return None
    block = head[0]
    corners = {}
    for m in CORNER.finditer(block):
        # Normalised to the same lowercase keys `_parse` uses, so a caller can
        # index `ori["ss"]` and `m["ss"]` interchangeably.
        corners[m.group(1).lower()] = dict(
            wns=float(m.group(2)), tns=float(m.group(3)), nvp=int(m.group(4)))
    return corners if len(corners) == 2 else None


# End shared checker feedback.


def score(case, output_dir, spec):
    entry = spec["run"]["entry_output"]
    out = os.path.abspath(os.path.join(output_dir, entry))
    case_dir = os.path.abspath(_case_dir(case))
    budget = case.get("judge_time_s", spec.get("limits", {}).get("judge_time_s"))
    m, text, failure = evaluate(case_dir, out, budget, [CHECKER], TCLLIB, CHECKER)
    if failure is not None:
        return failure
    if spec["run"].get("preserve_original_ancestry", False):
        failure = ancestry_verdict(case_dir, out)
        if failure is not None:
            return failure
    metrics = dict(setup_wns=m["ss"]["wns"], setup_tns=m["ss"]["tns"],
                   hold_wns=m["ff"]["wns"], hold_tns=m["ff"]["tns"], area=m["area"])
    original = _parse_ori(text)
    detail = dict(kind="accepted", official_metrics=metrics | {"ori_area": m["ori_area"]},
                  original_timing=original, diagnostics={"setup_nvp": m["ss"]["nvp"], "hold_nvp": m["ff"]["nvp"]})
    return dict(status="VALID", objective=None, objectives=metrics, legal=True,
                spec_constraint_valid=True, detail=detail)


def _case_dir(case):
    """Directory holding this case's four input files.

    The runner hands over an *absolute* staged copy of the input directory, so
    that is tried first. The library and the delay reports are `input_*` keys
    staged beside the tree, but a submission could in principle be handed only
    the tree, so the benchmark's own copy is the fallback -- it is the same
    bytes, pinned in the version record.
    """
    for cand in (case.get("input"), os.path.join(BASE, case["id"])):
        if cand and os.path.isdir(cand) and \
                os.path.exists(os.path.join(cand, "buf.lib")):
            return cand
    d = case.get("input")
    return d if (d and os.path.isdir(d)) else os.path.join(BASE, case["id"])
