"""Scoring adapter for ISPD 2008 3D Global Routing Contest.

Routes multi-layer 3D global routing benchmarks and evaluates them with the
official unmodified ``eval2008.pl`` script (via cost ``k = 1``).

## Official evaluator blind spots closed by this adapter

Verified directly by inspecting and running ``eval2008.pl``:
  1. **Unattached pin silent accept (P0, lines 391-394)**: When a pin is not
     reached by the net's routing tree, ``eval2008.pl`` prints
     ``net <n> pin (x,y,l) not attached`` to stdout, does NOT ``die``, and
     exits 0 with a numeric score. The adapter rejects any run containing
     ``not attached`` as ``INVALID``.
  2. **Out-of-bounds layers and tiles (P0, lines 291-354 & 484-495)**:
     ``eval2008.pl`` does not bounds-check ``x``, ``y``, or ``l`` (`l - 1`).
     Passing ``l = 0`` indexes Perl array element ``-1``; passing ``l > layers``
     or coordinates outside ``[0, gridx) x [0, gridy)`` auto-vivifies extra
     array slots that are NEVER scanned when computing ``Tot OF`` and ``Max OF``
     (allowing zero-overflow routing off the grid!). The adapter validates
     strict segment syntax, ``1 <= l <= layers``, and tile coordinates inside
     ``[llx, llx + gridx * xsize) x [lly, lly + gridy * ysize)`` before running
     ``eval2008.pl``.
  3. **Duplicate net blocks and unterminated blocks (lines 274-409)**:
     Duplicate net headers overwrite ``$netroutes[$ni]`` while double-charging
     capacity; EOF mid-block silently ends parsing. The adapter forbids
     duplicate net names and requires every block to close with ``!``.

## Objective representation

Return total overflow as the primary objective. The cohort compares integer
components separately and uses timed wirelength only at zero overflow.
"""
import gzip
import os
import re
import stat
import subprocess
import tempfile

ROOT = "/opt/eda-benchmark/evidence"
BASE = os.path.join(ROOT, "work/bench/ispd2008_gr")
EVAL = os.path.join(BASE, "eval2008.pl")

NET_HDR = re.compile(r"^\s*(\S+)\s+(\d+)(?:\s+(\d+))?\s*$")
SEG_RE = re.compile(r"^\s*\((\d+),(\d+),(\d+)\)-\((\d+),(\d+),(\d+)\)\s*$")
NOT_ATTACHED = re.compile(r"not attached\b")
SUMMARY_TAIL = re.compile(r"(\d+)\s+(\d+)\s+(\d+)\s*$")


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


def _open_input(inp):
    if inp.endswith(".gz"):
        return gzip.open(inp, "rt", encoding="latin-1")
    return open(inp, "r", encoding="latin-1")


def _case_header(inp):
    """Parse grid dimensions and tile origin/size from the first 7 lines."""
    with _open_input(inp) as f:
        m = re.match(r"^\s*grid\s+(\d+)\s+(\d+)\s+(\d+)\s*$", f.readline())
        if not m:
            raise ValueError("missing or invalid grid header")
        gridx, gridy, layers = map(int, m.groups())
        for expected in ("vertical capacity", "horizontal capacity",
                         "minimum width", "minimum spacing", "via spacing"):
            line = f.readline()
            if not line.lstrip().startswith(expected):
                raise ValueError(f"expected '{expected}' header line")
        m_orig = re.match(r"^\s*(\d+)\s+(\d+)\s+(\d+)\s+(\d+)\s*$", f.readline())
        if not m_orig:
            raise ValueError("missing origin/tile-size line")
        llx, lly, xsize, ysize = map(int, m_orig.groups())
    if gridx < 1 or gridy < 1 or layers < 1 or xsize < 1 or ysize < 1:
        raise ValueError("invalid non-positive grid or tile dimensions")
    return gridx, gridy, layers, llx, lly, xsize, ysize


def _check_records(stream, header):
    """Validate route syntax, tile/layer bounds, no duplicates, and '!' terminators."""
    gridx, gridy, layers, llx, lly, xsize, ysize = header
    max_x = llx + gridx * xsize
    max_y = lly + gridy * ysize
    seen_nets = set()
    in_net = None
    in_net_line = 0

    for line_no, line in enumerate(stream, 1):
        if in_net is None:
            if not line.strip():
                continue
            m = NET_HDR.match(line)
            if not m:
                raise ValueError(f"expected net header on line {line_no}")
            net_name = m.group(1)
            if net_name in seen_nets:
                raise ValueError(f"duplicate net block '{net_name}' on line {line_no}")
            seen_nets.add(net_name)
            in_net = net_name
            in_net_line = line_no
        else:
            if line.strip() == "!":
                in_net = None
                continue
            m = SEG_RE.match(line)
            if not m:
                raise ValueError(
                    f"invalid segment syntax in net '{in_net}' on line {line_no}"
                )
            x1, y1, l1, x2, y2, l2 = map(int, m.groups())
            if not (1 <= l1 <= layers and 1 <= l2 <= layers):
                raise ValueError(
                    f"layer out of 1..{layers} in net '{in_net}' on line {line_no}"
                )
            if not (llx <= x1 < max_x and llx <= x2 < max_x
                    and lly <= y1 < max_y and lly <= y2 < max_y):
                raise ValueError(
                    f"coordinate outside declared grid in net '{in_net}' on line {line_no}"
                )
            gx1 = (x1 - llx) // xsize
            gy1 = (y1 - lly) // ysize
            gx2 = (x2 - llx) // xsize
            gy2 = (y2 - lly) // ysize
            diff = (gx1 != gx2) + (gy1 != gy2) + (l1 != l2)
            if diff == 0:
                raise ValueError(f"zero-length segment in net '{in_net}' on line {line_no}")
            if diff > 1:
                raise ValueError(f"diagonal segment in net '{in_net}' on line {line_no}")

    if in_net is not None:
        raise ValueError(
            f"net block '{in_net}' starting on line {in_net_line} missing terminating '!'"
        )


def _evaluate(inp, out, budget):
    try:
        p = subprocess.run(
            ["perl", EVAL, "-H", inp, out],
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
        return "".join(parts), "", None
    return p.stdout or "", p.stderr or "", p.returncode


def _control(inp, budget):
    with tempfile.TemporaryDirectory(prefix="ispd2008_gr-control-") as folder:
        empty = os.path.join(folder, "empty.out")
        open(empty, "wb").close()
        try:
            stdout, stderr, rc = _evaluate(inp, empty, budget)
        except OSError as exc:
            return "error", f"could not start eval2008.pl: {exc}"
    combined = stdout + stderr
    if rc is None:
        said = f"did not finish within its {budget:g} s"
        return "timeout", said + (f" (its last words: {_tail(combined, 300)})" if combined.strip() else "")
    if "ERROR has unrouted net" in combined or (rc == 0 and SUMMARY_TAIL.search(stdout.strip())):
        return "verdict", _tail(combined, 300)
    return "error", f"gave no verdict (rc={rc}): " + _tail(combined)


def score(case, output_dir, spec):
    inp = os.path.join(BASE, case.get("basename") or case["id"] + ".3d.gr")
    if not os.path.exists(inp):
        return _err("JUDGE_ERROR", f"case input missing: {inp}")
    try:
        header = _case_header(inp)
    except (OSError, ValueError) as exc:
        return _err("JUDGE_ERROR", f"could not read case header: {exc}")
    if not os.path.isfile(EVAL):
        return _err("JUDGE_ERROR", f"evaluator script missing: {EVAL}")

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
            _check_records(stream, header)
    except OSError as exc:
        return _output_read_error(exc)
    except ValueError as exc:
        return _invalid_format(exc)

    budget = case.get("judge_time_s", spec.get("limits", {}).get("judge_time_s"))
    try:
        stdout, stderr, rc = _evaluate(inp, out, budget)
    except OSError as exc:
        return _err("JUDGE_ERROR", f"could not start eval2008.pl: {exc}")

    combined = stdout + "\n" + stderr
    if rc is not None:
        # Check for unattached pins (eval2008.pl prints these without dying!)
        unattached = [ln.strip() for ln in stdout.splitlines() if NOT_ATTACHED.search(ln)]
        err_lines = [ln.strip() for ln in combined.splitlines() if "ERROR" in ln]
        if unattached or err_lines or rc != 0:
            # Distinguish input-file errors from route errors.
            if any("ERROR missing input file" in ln for ln in err_lines):
                return _err("JUDGE_ERROR", "evaluator refused input: " + _tail(combined))
            reasons = (unattached + err_lines)[:8]
            if reasons or rc != 0:
                # If Perl died cleanly with a route ERROR or unattached pins, reject as INVALID.
                if unattached or any(
                    tag in combined for tag in (
                        "ERROR has unrouted net", "ERROR net ", "ERROR bad line"
                    )
                ):
                    return dict(status="INVALID", objective=None, legal=False,
                                spec_constraint_valid=False,
                                detail={"kind": "rejected",
                                        "reasons": reasons,
                                        "n_unattached": len(unattached),
                                        "n_errors": len(err_lines)})
                failure = f"exited with status {rc}: " + _tail(combined)
            else:
                failure = "gave no verdict: " + _tail(combined)
        else:
            lines = [ln.strip() for ln in stdout.splitlines() if ln.strip()]
            m = SUMMARY_TAIL.search(lines[-1]) if lines else None
            if m:
                tot_of, max_of, wl = map(int, m.groups())
                return dict(status="VALID", objective=tot_of, legal=True,
                            spec_constraint_valid=True,
                            detail={"total_overflow": tot_of,
                                    "max_overflow": max_of,
                                    "wirelength": wl,
                                    "via_cost": 1})
            failure = "printed no summary line: " + _tail(combined)
    else:
        failure = f"did not finish within its {budget:g} s"

    outcome, said = _control(inp, budget)
    if outcome != "verdict":
        return _err(
            "JUDGE_TIMEOUT" if outcome == "timeout" else "JUDGE_ERROR",
            f"evaluator {failure}; this was on the submission's output. The same evaluator "
            f"on an empty control output {said}",
        )

    return dict(status="INVALID", objective=None, legal=False,
                spec_constraint_valid=False,
                detail={"kind": "evaluator_stopped",
                        "evaluator": _tail(combined),
                        "exit_status": rc,
                        "control": "empty control output: " + said})
