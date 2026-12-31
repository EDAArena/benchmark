"""Score ISPD 2005 placements with legal.pl and hpwl.pl.

Keep the stated per-row containment rule and guard against overlaps missed by
the legacy row scan. Both upstream checkers ignore orientation. The bundled
placeholder is a control for a missing verdict: its legality summary may be
nonzero, but the corresponding Perl program must still produce a result.
"""
import bisect
import math
import os
import re
import shutil
import stat
import subprocess
import tempfile
import time

ROOT = "/opt/eda-benchmark/evidence"
TOOLS = os.path.join(ROOT, "work/bench/ispd2005")
LEGAL = os.path.join(TOOLS, "legal.pl")
HPWL = os.path.join(TOOLS, "hpwl.pl")

# Only `N` is legal (see the module docstring).
LEGAL_ORIENTATIONS = {"N"}

_INTEGER = re.compile(r"^[+-]?[0-9]+$")


def _err(status, detail, objective=None):
    return dict(status=status, objective=objective, legal=None,
                spec_constraint_valid=None, detail=detail)


def case_files(case):
    """The four Bookshelf files used by the Perl scripts."""
    d = case.get("input")
    if not d or not os.path.isdir(d):
        return None
    base = case.get("basename") or os.path.basename(os.path.normpath(d))
    return dict(dir=d, base=base,
                nodes=os.path.join(d, base + ".nodes"),
                nets=os.path.join(d, base + ".nets"),
                pl=os.path.join(d, base + ".pl"),
                scl=os.path.join(d, base + ".scl"))


def read_placement(path, *, unique=False):
    """inst -> (x, y, orient-or-None). Bookshelf `.pl` rows are
    `<inst> <x> <y> : <orient> [/FIXED]`; the orientation is optional in older
    files, so `/FIXED` in the fourth slot is the fixed marker, not an orientation."""
    out = {}
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            s = line.strip()
            if not s or s.startswith("#") or s.lower().startswith("ucla"):
                continue
            parts = s.replace(":", " ").split()
            if len(parts) < 3:
                continue
            try:
                x, y = int(parts[1]), int(parts[2])
            except ValueError:
                continue
            name = parts[0]
            if unique and name in out:
                raise ValueError(f"duplicate placement for object {name}")
            orient = parts[3] if len(parts) > 3 and parts[3] != "/FIXED" else None
            out[name] = (x, y, orient)
    return out


def read_terminals(nodes_path):
    """Terminal names, from the `NumTerminals : N` block at the end of .nodes
    (rows of `<name> <width> <height> terminal`)."""
    names = set()
    with open(nodes_path, encoding="utf-8", errors="replace") as f:
        for line in f:
            p = line.split()
            if len(p) >= 4 and p[-1] == "terminal":
                names.add(p[0])
    return names


def read_row_count(scl_path):
    with open(scl_path, encoding="utf-8", errors="replace") as f:
        for line in f:
            if line.strip().startswith("NumRows"):
                return int(line.split()[-1])
    return 0


def read_rows(scl_path):
    """[(y, x_start, x_end, height)] for every row, in file order.

    A row block is:

        CoreRow Horizontal
          Coordinate    :   616
          Height        :   12
          Sitewidth     :    1
          ...
          SubrowOrigin  :    609   NumSites  :  14054
        End

    `NumSites` shares its line with `SubrowOrigin`, and the block terminator is
    `End`, not `EndRow` -- reading only lines that start with the key silently
    yields zero rows.
    """
    rows, cur = [], {}
    with open(scl_path, encoding="utf-8", errors="replace") as f:
        for line in f:
            s = line.strip()
            if s.startswith("CoreRow"):
                cur = {}
            elif s.startswith("Coordinate"):
                cur["y"] = int(s.split(":")[1])
            elif s.startswith("Height"):
                cur["h"] = int(s.split(":")[1])
            elif s.startswith("Sitewidth"):
                cur["sw"] = int(s.split(":")[1])
            elif s.startswith("SubrowOrigin"):
                # `SubrowOrigin : 609  NumSites : 14054`
                parts = re.split(r"\s+", s)
                for i, tok in enumerate(parts):
                    if tok == "SubrowOrigin":
                        cur["x"] = int(parts[i + 2])
                    elif tok == "NumSites":
                        cur["ns"] = int(parts[i + 2])
            elif s == "End":
                if cur.get("y") is not None:
                    xs = cur.get("x", 0)
                    width = cur.get("ns", 0) * cur.get("sw", 1)
                    rows.append((cur["y"], xs, xs + width, cur.get("h", 0)))
                cur = {}
    return rows


def read_nodes(nodes_path):
    """inst -> (width, height). Includes terminals (they can overlap nothing but
    are not movable; the caller decides which is which)."""
    dims = {}
    with open(nodes_path, encoding="utf-8", errors="replace") as f:
        for line in f:
            p = line.split()
            if len(p) >= 3 and not line.lstrip().startswith("#"):
                try:
                    dims[p[0]] = (int(p[1]), int(p[2]))
                except ValueError:
                    continue
    return dims


def snapshot_placement(source, snapshot, known):
    """Read the records needed by the extra rules and normalize comments and colon spacing.

    The Perl readers only skip a standalone # token. Omit full-line comments
    from the private copy. Let the tools report unrecognized records.
    """
    positions = {}
    for number, raw in enumerate(source, 1):
        fields = raw.split()
        if not fields or fields[0].startswith("#"):
            continue
        name = fields[0]
        if name not in known:
            snapshot.write(raw)
            continue
        if len(fields) < 3:
            raise ValueError(f"line {number}: {name} needs two integer coordinates")
        y_text, colon, tail = fields[2].partition(":")
        if not _INTEGER.fullmatch(fields[1]) or not _INTEGER.fullmatch(y_text):
            raise ValueError(f"line {number}: {name} needs two integer coordinates")
        if name in positions:
            raise ValueError(f"line {number}: duplicate placement for object {name}")
        orientation_tokens = " ".join((tail, *fields[3:])).replace(":", " ").split()
        orient = orientation_tokens[0] if orientation_tokens else None
        if orient == "/FIXED":
            orient = None
        positions[name] = (int(fields[1]), int(y_text), orient)
        if colon:
            snapshot.write(" ".join((*fields[:2], y_text, colon, tail, *fields[3:])).rstrip() + "\n")
        else:
            snapshot.write(raw)
    return positions


def placement_area_violations(sol, dims, rows, terminals, limit=5):
    """Movable objects outside the placement area: `(count, examples)`.

    Check the vertical extent of the rows and the half-open x-range of each
    row the object spans. `sol` maps a name to `(x, y, orientation)`, `dims`
    to `(width, height)`, and `rows` holds the
    `(y, x_start, x_end, height)` tuples of `read_rows` in any order.
    """
    if not rows:
        raise ValueError("Bookshelf rows must be present")
    ordered = sorted(rows)
    ys = [row[0] for row in ordered]
    last = len(ordered) - 1
    low_y, high_y = ordered[0][0], ordered[last][0] + ordered[last][3]
    count, examples = 0, []

    def report(name, reason):
        nonlocal count
        count += 1
        if len(examples) < limit:
            width, height = dims[name]
            examples.append(f"{name} ({width}x{height} at x={sol[name][0]}, y={sol[name][1]}) {reason}")

    for name, (x, y, _) in sol.items():
        if name in terminals or name not in dims:
            continue
        width, height = dims[name]
        if width <= 0 or height <= 0:
            continue
        i = bisect.bisect_right(ys, y) - 1
        if i < 0:
            report(name, f"is below the placement rows (they span y={low_y} to y={high_y})")
            continue
        j = i
        while j < last and ordered[j + 1][0] < y + height:
            j += 1
        if j == last and y + height > high_y:
            report(name, f"extends above the placement rows (they end at y={high_y})")
            continue
        for index in range(i, j + 1):
            row_y, x_start, x_end, _ = ordered[index]
            if x < x_start:
                report(name, f"leaves row {index} (y={row_y}, x from {x_start} to {x_end}) on the left")
                break
            if x + width > x_end:
                report(name, f"leaves row {index} (y={row_y}, x from {x_start} to {x_end}) on the right")
                break
    return count, examples


def self_check_overlap(sol, dims, rows, terminals):
    """Return up to five positive-area overlaps involving a movable object."""
    strip_height = max(height for _, _, _, height in rows)
    if strip_height <= 0:
        raise ValueError("Bookshelf rows must have positive height")
    occupied = {}
    for name, (x, y, _) in sol.items():
        width, height = dims.get(name, (0, 0))
        if width <= 0 or height <= 0:
            continue
        top = y + height
        rect = (x, x + width, y, top, name, name in terminals)
        for index in range(y // strip_height, (top - 1) // strip_height + 1):
            occupied.setdefault(index, []).append(rect)

    examples = []
    seen = set()
    for rects in occupied.values():
        rects.sort()
        for i, left in enumerate(rects):
            for j in range(i + 1, len(rects)):
                right = rects[j]
                if right[0] >= left[1]:
                    break
                if ((left[5] and right[5])
                        or min(left[3], right[3]) <= max(left[2], right[2])):
                    continue
                pair = (left[4], right[4])
                if pair not in seen:
                    seen.add(pair)
                    examples.append(pair)
                    if len(examples) == 5:
                        return examples
    return examples


def run(argv, timeout=None, *, cwd=None):
    """The tool's output and exit status, or `(None, None)` when it did not finish within `timeout` seconds.

    `timeout` None (the organiser stated no limit on the evaluation) waits for the tool as long as it runs;
    the 3600 seconds this used to default to were the benchmark's own.
    """
    try:
        p = subprocess.run(argv, capture_output=True, text=True, errors="replace",
                           timeout=timeout, cwd=cwd)
        return (p.stdout or "") + (p.stderr or ""), p.returncode
    except subprocess.TimeoutExpired:
        return None, None


def parse_error_summary(out):
    """`<type>\t<count>` lines after ERROR SUMMARY. Returns {'0': n, ...}."""
    lines = out.splitlines()
    for i, ln in enumerate(lines):
        if "ERROR SUMMARY" in ln:
            counts = {}
            for row in lines[i + 1:]:
                m = re.match(r"\s*([0-3])\s+(\d+)\s*$", row)
                if m:
                    counts[m.group(1)] = int(m.group(2))
                elif counts:
                    break
            return counts
    return None


def legality_result(text):
    counts = parse_error_summary(text)
    if counts is not None and set(counts) == {"0", "1", "2", "3"}:
        return counts
    return None


def hpwl_result(text):
    match = re.search(r"^[ \t]*Total HPWL:[ \t]*([0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?)[ \t]*$",
                      text, re.MULTILINE)
    if not match:
        return None
    total = match.group(1)
    if total.isdecimal():
        return int(total)
    value = float(total)
    return value if math.isfinite(value) else None


def invalid(detail, *, legal=False, spec_constraint_valid=False):
    return dict(status="INVALID", objective=None, legal=legal,
                spec_constraint_valid=spec_constraint_valid, detail=detail)


def _control(argv, read_result, initial, workspace, budget):
    """The same tool on the case's initial placement, the trusted `.pl`: `(gave, words)`."""
    try:
        text, code = run([*argv[:4], initial, *argv[5:]], timeout=budget, cwd=workspace)
    except OSError as exc:
        return False, f"could not be run on the case's initial placement: {exc}"
    if text is None:
        return False, f"did not finish on the case's initial placement within {budget:g} s"
    if code != 0 or read_result(text) is None:
        return False, "gave no verdict on the case's initial placement: " + text.strip()[-300:]
    return True, "answered on the case's initial placement"


def run_stage(argv, read_result, initial, workspace, deadline, budget):
    """Attribute a missing verdict by asking the same tool about the trusted input.

    `deadline` and `budget` are the organiser's limit on the evaluation, or None when the organiser stated none:
    the tool is then run without a limit, and so is the control (`_control`).
    """
    stage = os.path.basename(argv[1])
    left = None if deadline is None else deadline - time.monotonic()
    try:
        result, code = (None, None) if left is not None and left <= 0 else run(argv, timeout=left, cwd=workspace)
        value = read_result(result) if code == 0 and result is not None else None
    except OSError as exc:
        return None, _err("JUDGE_ERROR", f"could not run {stage}: {exc}")
    if value is not None:
        return value, None

    detail = {"stage": stage, "exit_status": code, "tool_output": (
        result.strip()[-300:] if result is not None else "evaluation time limit exceeded"
    )}
    gave, control = _control(argv, read_result, initial, workspace, budget)
    if gave:
        return None, invalid(detail)
    return None, _err("JUDGE_TIMEOUT" if control.startswith("did not finish") else "JUDGE_ERROR", f"{stage} {control}")


def score(case, output_dir, spec):
    f = case_files(case)
    if not f or not all(os.path.isfile(f[k]) for k in ("nodes", "nets", "pl", "scl")):
        return _err("JUDGE_ERROR", "case files missing")
    perl = shutil.which("perl")
    if not perl or not all(os.path.isfile(path) and os.access(path, os.R_OK) for path in (LEGAL, HPWL)):
        return _err("JUDGE_ERROR", "Perl or an evaluator script is unavailable")
    try:
        init = read_placement(f["pl"], unique=True)
        dims = read_nodes(f["nodes"])
        terms = read_terminals(f["nodes"])
        rows = read_rows(f["scl"])
        row_count = read_row_count(f["scl"])
        with open(f["nets"], "rb"):
            pass
    except (OSError, ValueError, IndexError) as exc:
        return _err("JUDGE_ERROR", f"cannot read Bookshelf input: {exc}")
    if (not init or init.keys() != dims.keys() or not rows or len(rows) != row_count
            or any(h <= 0 or left >= right for _, left, right, h in rows)):
        return _err("JUDGE_ERROR", "inconsistent Bookshelf case input")

    name = spec["run"]["entry_output"]
    out = os.path.join(output_dir, name)
    try:
        mode = os.lstat(out).st_mode
    except FileNotFoundError:
        return _err("NO_OUTPUT", f"submission wrote no {name}")
    except PermissionError as exc:
        return invalid(f"cannot read {name}: {exc}")
    if not stat.S_ISREG(mode):
        kind = "is a directory" if stat.S_ISDIR(mode) else "is not a regular file"
        return invalid(f"{name} {kind}")

    with tempfile.TemporaryDirectory(prefix="ispd2005-judge-") as workspace:
        snapshot = os.path.join(workspace, name)
        with open(snapshot, "w", encoding="utf-8") as target:
            try:
                with open(out, encoding="utf-8", errors="replace") as source:
                    sol = snapshot_placement(source, target, dims)
            except (PermissionError, ValueError) as exc:
                return invalid(f"cannot read {name}: {exc}")
        if not sol:
            return invalid("solution file contains no placement rows")
        missing = [k for k in init if k not in sol]
        if missing:
            return invalid(f"{len(missing)} objects not placed, e.g. {missing[:3]}")
        for placed, (_, _, orientation) in sol.items():
            if orientation is not None and orientation not in LEGAL_ORIENTATIONS:
                return invalid(f"{placed} uses a forbidden orientation {orientation[:60]!r}", legal=True)

        outside, examples = placement_area_violations(sol, dims, rows, terms)
        if outside:
            return invalid({"outside_placement_area": outside, "examples": examples},
                           spec_constraint_valid=True)

        # A dense illegal placement can make legal.pl write overlap diagnostics
        # for every site. Reject these before it runs, including overlaps the
        # legacy row scan would otherwise miss.
        examples = self_check_overlap(sol, dims, rows, terms)
        if examples:
            return invalid({"overlaps": examples}, spec_constraint_valid=True)

        budget = case.get("judge_time_s", spec.get("limits", {}).get("judge_time_s"))
        deadline = None if budget is None else time.monotonic() + budget
        common = [f["nodes"], f["pl"], snapshot]
        counts, failure = run_stage([perl, LEGAL, *common, f["scl"], str(row_count)],
                                    legality_result, f["pl"], workspace, deadline, budget)
        if failure is not None:
            return failure
        if any(counts.values()):
            return invalid({"official_error_types": counts}, spec_constraint_valid=True)

        total, failure = run_stage([perl, HPWL, *common, f["nets"]],
                                   hpwl_result, f["pl"], workspace, deadline, budget)
        if failure is not None:
            return failure
        return dict(status="VALID", objective=total, legal=True,
                    spec_constraint_valid=True, detail={"error_types": counts})
