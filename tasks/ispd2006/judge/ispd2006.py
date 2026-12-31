"""Score ISPD 2006 placements with check_legality.pl, hpwl.pl, and check_density_target_for_nw1.pl.

Extends the hardened ISPD 2005 Bookshelf legality pipeline (row-extent
containment, N-only orientation, and full-strip overlap detection catching
row-0 overlaps missed by the legacy Perl row scan) with the official ISPD 2006
density-target penalty:

    scaled_hpwl = HPWL * (1 + scaled_overflow_per_bin / 100)

## Official script quirks handled faithfully

1. **Single unified official density script**: ``check_density_target_for_nw1.pl``
   is byte-for-byte identical to ``check_density_target.pl`` except for reading
   ``transformed.list`` from the current working directory. Running the
   unmodified official ``check_density_target_for_nw1.pl`` with an empty
   ``transformed.list`` for non-``newblue1`` designs and the official 64-line
   ``transformed.list`` for ``newblue1`` preserves 100% official semantics.
2. **Line-646 division-by-zero on perfect (zero-violation) placements (P0)**:
   When every bin satisfies ``utilization <= target_density`` (``$nviolation == 0``),
   line 646 of ``check_density_target_for_nw1.pl`` executes
   ``$avg_overflow = $summed_overflow / $nviolation;`` and aborts with
   ``Illegal division by zero at ... line 646.`` *after* completing all five
   phases and verifying every bin's capacity. When this exact signature occurs
   with zero ``ERROR:`` lines, the adapter independently verifies zero bin
   violations using the exact same bin grid in Python before recording
   ``scaled_overflow_per_bin = 0.0``.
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
TOOLS = os.path.join(ROOT, "work/bench/ispd2006")
LEGAL = os.path.join(TOOLS, "check_legality.pl")
HPWL = os.path.join(TOOLS, "hpwl.pl")
DENSITY = os.path.join(TOOLS, "check_density_target_for_nw1.pl")

LEGAL_ORIENTATIONS = {"N"}
_INTEGER = re.compile(r"^[+-]?[0-9]+$")
_FLOAT = r"([0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?)"


def _err(status, detail, objective=None):
    return dict(status=status, objective=objective, legal=None,
                spec_constraint_valid=None, detail=detail)


def invalid(detail, *, legal=False, spec_constraint_valid=False):
    return dict(status="INVALID", objective=None, legal=legal,
                spec_constraint_valid=spec_constraint_valid, detail=detail)


def case_files(case):
    d = case.get("input")
    if not d or not os.path.isdir(d):
        return None
    base = case.get("basename") or os.path.basename(os.path.normpath(d))
    tl = os.path.join(d, "transformed.list")
    return dict(
        dir=d,
        base=base,
        nodes=os.path.join(d, base + ".nodes"),
        nets=os.path.join(d, base + ".nets"),
        pl=os.path.join(d, base + ".pl"),
        scl=os.path.join(d, base + ".scl"),
        transformed_list=tl if os.path.isfile(tl) else None,
    )


def read_placement(path, *, unique=False):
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


def read_transformed_list(path):
    if not path or not os.path.isfile(path):
        return set()
    names = set()
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            parts = line.split()
            if len(parts) == 1:
                names.add(parts[0])
    return names


def snapshot_placement(source, snapshot, known, terminals):
    positions = {}
    for number, raw in enumerate(source, 1):
        fields = raw.split()
        if not fields or fields[0].startswith("#"):
            continue
        name = fields[0]
        if name not in known:
            if fields == ["UCLA", "pl", "1.0"]:
                snapshot.write(raw)
                continue
            raise ValueError(f"line {number}: unknown placement record")
        if len(fields) < 3:
            raise ValueError(f"line {number}: {name} needs two integer coordinates")
        y_text, colon, tail = fields[2].partition(":")
        if not _INTEGER.fullmatch(fields[1]) or not _INTEGER.fullmatch(y_text):
            raise ValueError(f"line {number}: {name} needs two integer coordinates")
        if name in positions:
            raise ValueError(f"line {number}: duplicate placement for object {name}")
        orientation_tokens = " ".join((tail, *fields[3:])).replace(":", " ").split()
        if name in terminals and orientation_tokens[-1:] == ["/FIXED"]:
            orientation_tokens.pop()
        if len(orientation_tokens) > 1 or "/FIXED" in orientation_tokens:
            raise ValueError(f"line {number}: unexpected placement attributes for {name}")
        orient = orientation_tokens[0] if orientation_tokens else None
        positions[name] = (int(fields[1]), int(y_text), orient)
        if colon:
            snapshot.write(" ".join((*fields[:2], y_text, colon, tail, *fields[3:])).rstrip() + "\n")
        else:
            snapshot.write(raw)
    return positions


def placement_area_violations(sol, dims, rows, terminals, limit=5):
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


def verify_zero_density_violations(sol, dims, rows, terminals, transformed, target_density):
    """Independently verify that every bin satisfies utilization <= target_density.

    Mirrors the exact bin grid of ``check_density_target_for_nw1.pl`` (lines
    189-644) to guard the line-646 zero-violation division-by-zero bug.
    """
    row_height = rows[0][3]
    win_lx = min(r[1] for r in rows)
    win_hx = max(r[2] for r in rows)
    win_ly = min(r[0] for r in rows)
    win_hy = max(r[0] + r[3] for r in rows)
    xunit = row_height * 10
    yunit = row_height * 10
    xdim = math.ceil((win_hx - win_lx) / xunit)
    ydim = math.ceil((win_hy - win_ly) / yunit)

    nbins = xdim * ydim
    cap = [0] * nbins
    musage = [0] * nbins
    fusage = [0] * nbins

    # Compute exact row area inside each bin
    for row_y, r_lx, r_hx, r_h in rows:
        r_hy = row_y + r_h
        by0 = max(0, (row_y - win_ly) // yunit)
        by1 = min(ydim - 1, (r_hy - 1 - win_ly) // yunit)
        bx0 = max(0, (r_lx - win_lx) // xunit)
        bx1 = min(xdim - 1, (r_hx - 1 - win_lx) // xunit)
        for j in range(by0, by1 + 1):
            b_ly = win_ly + j * yunit
            b_hy = win_hy if j == ydim - 1 else b_ly + yunit
            oy = min(r_hy, b_hy) - max(row_y, b_ly)
            if oy <= 0:
                continue
            row_off = j * xdim
            for i in range(bx0, bx1 + 1):
                b_lx = win_lx + i * xunit
                b_hx = win_hx if i == xdim - 1 else b_lx + xunit
                ox = min(r_hx, b_hx) - max(r_lx, b_lx)
                if ox > 0:
                    cap[row_off + i] += ox * oy

    fixed_names = terminals | transformed
    for name, (ox, oy, _) in sol.items():
        w, h = dims[name]
        if w <= 0 or h <= 0:
            continue
        o_hx, o_hy = ox + w, oy + h
        is_fixed = name in fixed_names
        if is_fixed and (o_hx < win_lx or ox > win_hx or o_hy < win_ly or oy > win_hy):
            continue
        bx0 = (ox - win_lx) // xunit
        by0 = (oy - win_ly) // yunit
        bx1 = (o_hx - win_lx) // xunit
        by1 = (o_hy - win_ly) // yunit
        if bx0 < 0 or by0 < 0 or bx1 > xdim or by1 > ydim:
            return False
        if bx1 == xdim:
            bx1 -= 1
        if by1 == ydim:
            by1 -= 1
        target_arr = fusage if is_fixed else musage
        for j in range(by0, by1 + 1):
            b_ly = win_ly + j * yunit
            b_hy = win_hy if j == ydim - 1 else b_ly + yunit
            dy = min(o_hy, b_hy) - max(oy, b_ly)
            if dy <= 0:
                continue
            row_off = j * xdim
            for i in range(bx0, bx1 + 1):
                b_lx = win_lx + i * xunit
                b_hx = win_hx if i == xdim - 1 else b_lx + xunit
                dx = min(o_hx, b_hx) - max(ox, b_lx)
                if dx > 0:
                    target_arr[row_off + i] += dx * dy

    for idx in range(nbins):
        if musage[idx] + fusage[idx] > cap[idx]:
            return False
        free_space = cap[idx] - fusage[idx]
        if free_space > 0 and (musage[idx] / free_space) > target_density:
            return False
    return True


def run(argv, timeout=None, *, cwd=None):
    try:
        p = subprocess.run(argv, capture_output=True, text=True, errors="replace",
                           timeout=timeout, cwd=cwd)
        return (p.stdout or "") + (p.stderr or ""), p.returncode
    except subprocess.TimeoutExpired:
        return None, None


def parse_error_summary(out):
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
    match = re.search(
        rf"^[ \t]*Total HPWL:[ \t]*{_FLOAT}(?:[ \t]+\([^\n]*\))?[ \t]*$",
        text,
        re.MULTILINE,
    )
    if not match:
        return None
    total = match.group(1)
    if total.isdecimal():
        return int(total)
    value = float(total)
    return value if math.isfinite(value) else None


def density_result(text):
    match = re.search(rf"Scaled Overflow per bin:[ \t]*{_FLOAT}", text)
    if not match:
        return None
    val = float(match.group(1))
    if not math.isfinite(val) or val < 0.0:
        return None
    vm = re.search(r"Violation num:[ \t]*(\d+)", text)
    nviol = int(vm.group(1)) if vm else None
    return val, nviol


def _control(argv, read_result, initial, workspace, budget, pl_arg_index=4):
    ctrl_argv = list(argv)
    ctrl_argv[pl_arg_index] = initial
    try:
        text, code = run(ctrl_argv, timeout=budget, cwd=workspace)
    except OSError as exc:
        return False, f"could not be run on the case's initial placement: {exc}"
    if text is None:
        return False, f"did not finish on the case's initial placement within {budget:g} s"
    if code != 0 or read_result(text) is None:
        return False, "gave no verdict on the case's initial placement: " + text.strip()[-300:]
    return True, "answered on the case's initial placement"


def run_stage(argv, read_result, initial, workspace, deadline, budget):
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
    if not perl or not all(os.path.isfile(path) and os.access(path, os.R_OK) for path in (LEGAL, HPWL, DENSITY)):
        return _err("JUDGE_ERROR", "Perl or an evaluator script is unavailable")

    raw_td = case.get("input_density_target")
    try:
        target_density = float(raw_td)
        if not (0.0 < target_density <= 1.0):
            raise ValueError(f"out-of-range density target: {raw_td}")
    except (TypeError, ValueError) as exc:
        return _err("JUDGE_ERROR", f"invalid case density target: {exc}")

    try:
        init = read_placement(f["pl"], unique=True)
        dims = read_nodes(f["nodes"])
        terms = read_terminals(f["nodes"])
        rows = read_rows(f["scl"])
        row_count = read_row_count(f["scl"])
        transformed = read_transformed_list(f["transformed_list"])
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

    with tempfile.TemporaryDirectory(prefix="ispd2006-judge-") as workspace:
        snapshot = os.path.join(workspace, name)
        with open(snapshot, "w", encoding="utf-8") as target:
            try:
                with open(out, encoding="utf-8", errors="replace") as source:
                    sol = snapshot_placement(source, target, dims, terms)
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

        hpwl, failure = run_stage([perl, HPWL, *common, f["nets"]],
                                  hpwl_result, f["pl"], workspace, deadline, budget)
        if failure is not None:
            return failure

        # Prepare transformed.list in workspace (official 64-line list for newblue1, empty otherwise)
        tl_dst = os.path.join(workspace, "transformed.list")
        if f["transformed_list"]:
            shutil.copy2(f["transformed_list"], tl_dst)
        else:
            open(tl_dst, "wb").close()

        left = None if deadline is None else deadline - time.monotonic()
        dens_argv = [perl, DENSITY, f["nodes"], snapshot, f["scl"], str(raw_td)]
        try:
            d_text, d_code = (
                (None, None) if left is not None and left <= 0
                else run(dens_argv, timeout=left, cwd=workspace)
            )
        except OSError as exc:
            return _err("JUDGE_ERROR", f"could not run {os.path.basename(DENSITY)}: {exc}")

        used_zero_fallback = False
        scaled_of = None
        nviolation = None
        if d_code == 0 and d_text is not None:
            parsed = density_result(d_text)
            if parsed is not None:
                scaled_of, nviolation = parsed
        elif (d_text is not None
              and "Phase 5: Congestion map construction is done." in d_text
              and "Illegal division by zero" in d_text
              and "line 646" in d_text
              and "ERROR:" not in d_text):
            # Official line-646 bug when $nviolation == 0; independently verify zero violations.
            if verify_zero_density_violations(sol, dims, rows, terms, transformed, target_density):
                scaled_of = 0.0
                nviolation = 0
                used_zero_fallback = True

        if scaled_of is None:
            if d_text is None:
                return _err("JUDGE_TIMEOUT", f"{os.path.basename(DENSITY)} timed out on a legal placement")
            if "ERROR:" in d_text:
                return invalid({"stage": os.path.basename(DENSITY), "exit_status": d_code,
                                "tool_output": d_text.strip()[-400:]})
            return _err("JUDGE_ERROR", f"{os.path.basename(DENSITY)} gave no density score "
                        f"(rc={d_code}): {d_text.strip()[-300:]}")

        scaled_hpwl = float(hpwl) * (1.0 + scaled_of / 100.0)
        return dict(
            status="VALID",
            objective=scaled_hpwl,
            legal=True,
            spec_constraint_valid=True,
            detail={
                "hpwl": hpwl,
                "density_target": target_density,
                "scaled_overflow_per_bin": scaled_of,
                "scaled_hpwl": scaled_hpwl,
                "violation_bins": nviolation,
                "error_types": counts,
                "zero_violation_fallback": used_zero_fallback,
            },
        )
