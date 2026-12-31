"""Scoring adapter for CPIPC 2025 task 1.

The checker takes a *case directory* and reads `design.route.out` from it,
alongside design.info/topo/net/fpga.out.

That interface is a trap, and this adapter exists partly to defuse it. The
data package ships a `design.route.out` inside the sample and case05
directories -- files the data provider has confirmed were packaged by mistake.
Calling `checker <case_dir>` therefore scores *that* file, not the
submission's. An earlier version of this adapter did exactly that and reported
"VALID 41.2" for a submission that had produced a different file (recorded
output_sha256 912656fb… vs the shipped 671f682e…). Every other case then
failed with "cannot find the file …/design.route.out", which is what finally
exposed it.

Stage the original inputs and only the submission's route and optional new
topology in a private directory. The checker needs both the original and
new topologies to assess the channel changes.

The organiser's checker decides coverage, channel capacity, reconfiguration
scope, and maximum delay. Check matrix structure before running it. After a
score, check route delimiters, references, endpoints, and repeated blocks.
A malformed route may get a line hint, generated only on the failure path.

Run the same checker on the staged case inputs and an empty route when a
refusal has not established that the checker and case inputs work, or when
the checker stops without a verdict on the submission.

"""
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
from unicodedata import decimal

CHECKER = "/opt/eda-benchmark/evidence/work/bench/cpipc2025/public/checker"

# Files the checker reads from the case directory. design.route.out is
# deliberately absent -- it is supplied by the submission.
CASE_INPUTS = ("design.info", "design.topo", "design.net", "design.fpga.out")

# Exceptions the checker's parsers raise on a file they cannot read. Any other
# abnormal end is not a parser's.
PARSER_ERRORS = ("ValueError", "IndexError", "KeyError", "TypeError", "AttributeError",
                 "UnicodeDecodeError")
READ_FAILURE = "the checker could not read the output:"
SCORE = re.compile(r"Score of max delay\s*=\s*([0-9.]+)")
CONTROL_S = 300


def fpga_names(info):
    names = []
    for line in info.read_text(encoding="utf-8").splitlines():
        if line.strip():
            name, max_io = line.split()
            int(max_io)
            names.append(name)
    if not names or len(set(names)) != len(names):
        raise ValueError("expected one resource row per FPGA")
    return names


def output_integer(field):
    try:
        return int(field)
    except ValueError:
        # The checker's Python accepts long runs of leading zeroes. Strip
        # them only after checking the usual signed decimal integer syntax.
        match = re.fullmatch(r"([+-]?)(\d(?:_?\d)*)", field.strip())
        if not match:
            raise
        sign, digits = match.groups()
        significant = "".join(str(decimal(digit)) for digit in digits if digit != "_").lstrip("0")
        return int(sign + (significant or "0"))


def validate_topology(path, names):
    """Require an ordered, symmetric adjacency matrix of channel counts."""
    matrix = []
    with path.open(encoding="utf-8") as source:
        rows = (line for line in source if line.strip())
        for index, name in enumerate(names):
            label, separator, channels = next(rows, "").partition(":")
            fields = channels.strip().split(",")
            if label.strip() != name or not separator or len(fields) != len(names):
                raise ValueError(f"Invalid topology matrix row for {name}")
            try:
                row = [output_integer(field) for field in fields]
            except ValueError as exc:
                raise ValueError(f"Invalid topology matrix row for {name}: expected integer channel counts") from exc
            if any(count < 0 for count in row):
                raise ValueError(f"Invalid topology matrix row for {name}: channel counts are nonnegative")
            if row[index] or any(row[j] != other[index] for j, other in enumerate(matrix)):
                raise ValueError("Topology must be symmetric with zero diagonal")
            matrix.append(row)
        if next(rows, None) is not None:
            raise ValueError("Unexpected rows in topology matrix")


def net_terminals(folder, names):
    """Map each input net to its sequence of terminal FPGAs, source first."""
    fpgas = {name: index for index, name in enumerate(names, 1)}
    placements = {}
    with (folder / "design.fpga.out").open(encoding="utf-8") as source:
        for line in source:
            if line.strip():
                name, nodes = line.split(":", 1)
                placements.update(dict.fromkeys(nodes.split(), fpgas[name.strip()]))

    terminals = []
    with (folder / "design.net").open(encoding="utf-8") as source:
        for line in source:
            src, _, *sinks = line.split()
            terminals.append((placements[src], *(placements[sink] for sink in sinks)))
    return terminals


def validate_route_paths(path, terminals, fpga_count):
    """Check that the route has unambiguous delimiters and legal references."""
    net = None
    blocks = {}
    earlier_paths = {}
    with path.open(encoding="utf-8") as source:
        for number, raw in enumerate(source, 1):
            line = raw.strip()
            if not line:
                continue
            if line.startswith("[net"):
                fields = line.split()
                # The checker drops the last character of this token when
                # counting nets per link.
                if len(fields) < 2 or not fields[1].endswith("]"):
                    raise ValueError(f"{path.name} line {number}: put ']' immediately after the net index")
                try:
                    net = output_integer(fields[1][:-1])
                except ValueError as exc:
                    raise ValueError(f"{path.name} line {number}: cannot read net index") from exc
                if not 1 <= net <= len(terminals):
                    raise ValueError(f"{path.name} line {number}: net index {net} is out of range")
                if net in blocks:
                    _, previous_paths = blocks[net]
                    earlier_paths.setdefault(net, set()).update(previous_paths)
                paths = set()
                blocks[net] = (number, paths)
                continue

            # A path without an opening bracket is omitted from link loads.
            if not line.startswith("["):
                raise ValueError(f"{path.name} line {number}: begin the path with a bracketed FPGA sequence")
            prefix, separator, _ = line.partition("]")
            try:
                hops = [output_integer(index) for index in prefix.strip("[ ").split(",")]
            except ValueError as exc:
                raise ValueError(f"{path.name} line {number}: cannot read FPGA indices") from exc
            if not separator or net is None:
                raise ValueError(f"{path.name} line {number}: cannot read a path for the current net")
            for index in hops:
                if not 1 <= index <= fpga_count:
                    raise ValueError(f"{path.name} line {number}: FPGA index {index} is out of range")
            if len(hops) == 1:
                continue
            start, *sinks = terminals[net - 1]
            if hops[0] != start:
                raise ValueError(f"{path.name} line {number}: net {net} path must start at source FPGA {start}")
            if hops[-1] not in sinks:
                raise ValueError(f"{path.name} line {number}: FPGA {hops[-1]} is not a sink FPGA of net {net}")
            paths.add(tuple(hops))

    # The checker counts link usage from the last block for each net.
    for net, previous_paths in earlier_paths.items():
        number, final_paths = blocks[net]
        if not previous_paths <= final_paths:
            raise ValueError(f"{path.name} line {number}: final block for net {net} must include all earlier paths")


def route_file_problem(lines):
    """Why the official checker cannot read this `design.route.out`, or None.

    The checker parses the file twice and guards nothing. `parse_route_file`
    reads a `[net <n>]` header as `int(line.split()[1][:-1])` and a bracketed
    path as the `int`s between the first `[` and the first `]`, and raises
    KeyError for a bracketed path that precedes every header. `parse_route_out`
    reads the header as `int(line.strip("[]").split()[1])` and every other
    non-empty line as `[path] <delay>` with `float(parts[1])`. This names the
    first line either parser would reject.

    It decides nothing (module docstring): the checker is run, and when its
    parsers end it the line named here is a hint in the detail.
    """
    header_seen = False
    if isinstance(lines, str):
        lines = lines.splitlines()
    for number, raw in enumerate(lines, 1):
        line = raw.strip()
        if not line:
            continue
        if line.startswith("[net"):
            try:
                int(line.split()[1][:-1])
                int(line.strip("[]").split()[1])
            except (IndexError, ValueError):
                return _line_problem(number, line, "a net header must be '[net <index>]'")
            header_seen = True
            continue
        bracketed = line.startswith("[") and "]" in line
        if bracketed and not header_seen:
            return _line_problem(number, line, "a path appears before the first '[net <index>]' header")
        parts = line.split("]")
        try:
            if bracketed:
                [int(field) for field in parts[0][1:].split(",")]
            [int(field) for field in parts[0].strip("[ ").split(",")]
            float(parts[1].strip().strip("[] "))
        except (IndexError, ValueError):
            return _line_problem(number, line, "expected '[<fpga>,<fpga>,...] [<delay>]' with whole "
                                               "FPGA numbers and a numeric delay")
    return None


def _line_problem(number, line, expected):
    shown = line if len(line) <= 80 else line[:77] + "..."
    return f"design.route.out line {number} is {shown!r}: {expected}"


def route_output_problem(path):
    """Give a line hint after the checker has failed to parse the route."""
    try:
        with Path(path).open(encoding="utf-8") as source:
            return route_file_problem(source)
    except UnicodeDecodeError:
        return "design.route.out is not UTF-8 text, which the checker needs"
    except OSError:
        return None


def refusal_detail(output):
    """The checker line that explains its refusal, or None if it made none."""
    lines = output.splitlines()
    bad = [line for line in lines
           if "ERROR" in line or "exceeding the limit" in line or "not routed" in line
           or line.lower().startswith("exceed")]
    error = [line for line in bad if line.lstrip().startswith("ERROR")]
    unrouted = [line for line in lines if "does not has routed path" in line]
    if "Traceback (most recent call last)" in output:
        last = next((line.strip() for line in reversed(lines) if line.strip()), "")
        return f"{READ_FAILURE} {last[:150]}" if last.startswith(PARSER_ERRORS) else None
    if error:
        return error[0][:200]
    if unrouted:
        return unrouted[0][:200]
    if bad:
        return bad[0][:200]
    return None


def _control(case_dir, budget=CONTROL_S):
    """The same checker on the case's inputs with an empty `design.route.out`: `(gave_verdict, words)`."""
    with tempfile.TemporaryDirectory(prefix="cp25p1-control-") as folder:
        try:
            for name in CASE_INPUTS:
                shutil.copyfile(Path(case_dir) / name, Path(folder) / name)
            Path(folder, "design.route.out").write_bytes(b"")
            proc = subprocess.run([CHECKER, folder], capture_output=True, text=True, timeout=budget)
        except subprocess.TimeoutExpired:
            return False, f"did not finish within its {budget:g} s"
        except OSError as exc:
            return False, f"could not run: {exc}"
        if proc.returncode < 0:
            return False, f"died with signal {-proc.returncode}"
        output = proc.stdout + proc.stderr
        score = SCORE.search(output)
        detail = refusal_detail(output)
        if proc.returncode == 0 and score:
            return True, score[0]
        if proc.returncode == 1 and detail and detail.startswith("Net ") and "does not has routed path" in detail:
            return True, detail
        return False, f"ended without a verdict (exit status {proc.returncode}): {output.strip()[-300:]}"


def _stopped(case_dir, what):
    """The checker stopped on the submission's output: the control says whose that is."""
    gave, control = _control(case_dir)
    if gave:
        return dict(status="INVALID", objective=None, legal=False, spec_constraint_valid=None,
                    detail=f"the checker {what} on this output; the same checker on an empty design.route.out "
                           f"for this case answered: {control}")
    return _err("JUDGE_TIMEOUT" if control.startswith("did not finish") else "JUDGE_ERROR",
                f"the checker {what} on the output; the same checker on an empty design.route.out {control}")


def _checked_refusal(case_dir, verdict):
    """Keep a refusal only if the case and checker can evaluate an empty route."""
    gave, control = _control(case_dir)
    if gave:
        return verdict
    return _err("JUDGE_TIMEOUT" if control.startswith("did not finish") else "JUDGE_ERROR",
                f"the checker on an empty design.route.out for this case {control}")


def _err(status, detail, objective=None):
    return dict(status=status, objective=objective, legal=False,
                spec_constraint_valid=None, detail=detail)


def stage_answer(source, destination, *, required):
    """Copy a regular result without following links, or report a delivery problem."""
    try:
        mode = source.lstat().st_mode
    except FileNotFoundError:
        return _err("NO_OUTPUT", f"submission wrote no {source.name}") if required else None
    except PermissionError as exc:
        return _err("INVALID", f"cannot read {source.name}: {exc.strerror or exc}")
    if not stat.S_ISREG(mode):
        detail = "is a directory" if stat.S_ISDIR(mode) else "is not a regular file"
        return _err("INVALID", f"{source.name} {detail}; write a regular file")
    try:
        input_file = source.open("rb")
    except (PermissionError, FileNotFoundError) as exc:
        return _err("INVALID", f"cannot read {source.name}: {exc.strerror or exc}")
    with input_file, destination.open("wb") as copied:
        shutil.copyfileobj(input_file, copied)
    return None


def score(case, output_dir, spec):
    case_dir = Path(case["input"])
    if not case_dir.is_dir():
        return _err("JUDGE_ERROR", f"case directory does not exist: {case_dir}")
    if not Path(CHECKER).is_file() or not os.access(CHECKER, os.X_OK):
        return _err("JUDGE_ERROR", "checker is missing or is not executable")

    output = Path(output_dir)
    entry = output / spec["run"]["entry_output"]
    topology = output / "design.newtopo"
    budget = case.get("judge_time_s", spec.get("limits", {}).get("judge_time_s"))
    with tempfile.TemporaryDirectory(prefix="judge_cp25_") as folder:
        staged = Path(folder)
        try:
            for name in CASE_INPUTS:
                original = case_dir / name
                if not original.is_file():
                    return _err("JUDGE_ERROR", f"missing or non-regular case input {name}")
                shutil.copyfile(original, staged / name)
        except OSError as exc:
            return _err("JUDGE_ERROR", f"cannot stage case input {name}: {exc}")
        try:
            names = fpga_names(staged / "design.info")
        except (OSError, ValueError) as exc:
            return _err("JUDGE_ERROR", f"cannot read case input design.info: {exc}")
        try:
            terminals = net_terminals(staged, names)
        except (OSError, ValueError, KeyError) as exc:
            return _err("JUDGE_ERROR", f"cannot read case net terminals: {exc}")

        route = staged / entry.name
        revised = staged / topology.name
        try:
            verdict = stage_answer(entry, route, required=True)
            if verdict is not None:
                if verdict["status"] == "INVALID":
                    verdict["spec_constraint_valid"] = False
                return _checked_refusal(staged, verdict)
            verdict = stage_answer(topology, revised, required=False)
            if verdict is not None:
                return _checked_refusal(staged, verdict)
            if revised.exists():
                try:
                    validate_topology(revised, names)
                except ValueError as exc:
                    return _checked_refusal(staged, _err("INVALID", f"{topology.name}: {exc}"))
        except OSError as exc:
            return _err("JUDGE_ERROR", f"could not stage output files: {exc}")

        try:
            proc = subprocess.run([CHECKER, folder], capture_output=True, text=True, timeout=budget)
        except subprocess.TimeoutExpired:
            return _stopped(staged, f"did not finish within {budget:g} s")
        except OSError as exc:
            return _err("JUDGE_ERROR", f"checker could not be started: {exc}")
        if proc.returncode < 0:
            return _stopped(staged, f"died with signal {-proc.returncode}")

        out = proc.stdout + proc.stderr
        match = SCORE.search(out) if proc.returncode == 0 else None
        detail = refusal_detail(out)
        if detail and detail.startswith(READ_FAILURE):
            hint = route_output_problem(route)
            return _stopped(staged, detail[len("the checker "):] + (f" ({hint})" if hint else ""))
        if proc.returncode not in (0, 1) or (detail is None and match is None):
            return _stopped(staged, f"gave no verdict (exit status {proc.returncode})")
        if detail:
            verdict = _err("INVALID", detail)
            if detail.startswith("ERROR: FPGA pair ") or "does not has routed path" in detail:
                return verdict
            return _checked_refusal(staged, verdict)

        try:
            validate_route_paths(route, terminals, len(names))
        except ValueError as exc:
            return _err("INVALID", str(exc))
        except OSError as exc:
            return _err("JUDGE_ERROR", f"cannot read staged {route.name}: {exc}")

    return dict(status="VALID", objective=float(match.group(1)), legal=True,
                spec_constraint_valid=None, detail=None)
