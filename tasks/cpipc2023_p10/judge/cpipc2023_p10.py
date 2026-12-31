r"""Scoring adapter for CPIPC 2023 Problem 10 -- Layout Pattern Matching (Semitronix / 广立微).

Wraps the official `pmJudge.py` evaluator with two critical pre-checks that
guard against defects in the raw contest script:
  1. `pmJudge.py` crashes with `ValueError: min() arg is an empty sequence` if a
     non-empty line contains no `(x,y)` coordinate pairs (e.g. malformed text).
  2. `pmJudge.py` converts parsed polygons into a Python `set()` without checking
     that each line has 4 vertices or rejecting duplicate marker outputs.

This adapter validates trusted inputs (`layout`, `lib`, `answer`, `pmJudge.py`)
first, checks untrusted output file shape (`NO_OUTPUT` / `INVALID`), validates
that every non-empty line in `res.txt` is a 4-vertex polygon without duplicate
markers, normalizes `(x, y)` whitespace to `(x,y)` so `pmJudge.py`'s `\((d+),(d+)\)`
regex parses cleanly, runs `pmJudge.py`, and reports `diff_markers = FP + FN`
(minimize; `0` = exact 10/10 sub-question correctness).
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
from typing import Any

ROOT = os.environ.get("EDA_BENCH_EVIDENCE", "/opt/eda-benchmark/evidence")
BASE = os.path.join(ROOT, "work/bench/cpipc2023_p10")
JUDGE_PY = os.path.join(BASE, "judge/pmJudge.py")

LINE_RE = re.compile(
    r"^\s*\(\s*(\d+)\s*,\s*(\d+)\s*\)\s*,\s*"
    r"\(\s*(\d+)\s*,\s*(\d+)\s*\)\s*,\s*"
    r"\(\s*(\d+)\s*,\s*(\d+)\s*\)\s*,\s*"
    r"\(\s*(\d+)\s*,\s*(\d+)\s*\)\s*$"
)
MATCH_CNT_RE = re.compile(r"正确匹配的maker数量为:\s*(\d+)\.")
FP_CNT_RE = re.compile(r"错误匹配的maker数量为:\s*(\d+)\.")
FN_CNT_RE = re.compile(r"遗漏匹配的maker数量为:\s*(\d+)\.")


def _verdict(status: str, objective: int | None = None, reason: str = "", detail: dict[str, Any] | None = None) -> dict[str, Any]:
    legal = True if status == "VALID" else (False if status == "INVALID" else None)
    d = dict(detail or {})
    if reason:
        d["reason"] = reason
    return {
        "status": status,
        "objective": objective,
        "legal": legal,
        "spec_constraint_valid": legal,
        "detail": d,
    }


def _resolve_path(raw: str | None) -> Path | None:
    if not raw:
        return None
    p = Path(str(raw))
    if p.is_absolute():
        return p
    cand = Path(ROOT) / p
    if cand.exists():
        return cand
    # Fallback relative to BASE if needed
    sub = str(raw)
    prefix = "work/bench/cpipc2023_p10/"
    if sub.startswith(prefix):
        return Path(BASE) / sub[len(prefix) :]
    return cand


def _canonicalize_ccw(pts: list[tuple[int, int]]) -> tuple[tuple[int, int], ...]:
    lb = min(pts, key=lambda p: (p[0], p[1]))
    idx = pts.index(lb)
    return tuple(pts[idx:] + pts[:idx])


def _validate_and_normalize_res(res_path: Path) -> tuple[list[str], int]:
    """Validate every non-empty line has 4 integer vertices and no duplicate markers."""
    norm_lines: list[str] = []
    seen: set[tuple[tuple[int, int], ...]] = set()
    with res_path.open("r", encoding="utf-8", errors="strict") as f:
        for lineno, raw in enumerate(f, 1):
            stripped = raw.strip()
            if not stripped:
                continue
            m = LINE_RE.match(stripped)
            if not m:
                raise ValueError(
                    f"line {lineno}: expected 4 vertices '(x1,y1),(x2,y2),(x3,y3),(x4,y4)', got {stripped[:80]!r}"
                )
            nums = [int(x) for x in m.groups()]
            pts = [(nums[0], nums[1]), (nums[2], nums[3]), (nums[4], nums[5]), (nums[6], nums[7])]
            if len(set(pts)) != 4:
                raise ValueError(f"line {lineno}: degenerate marker rectangle with duplicate vertices")
            canon = _canonicalize_ccw(pts)
            (left, bottom), _, (right, top), _ = canon
            expected = ((left, bottom), (right, bottom), (right, top), (left, top))
            if left >= right or bottom >= top or canon != expected:
                raise ValueError(f"line {lineno}: expected a counter-clockwise axis-aligned rectangle")
            if canon in seen:
                raise ValueError(f"line {lineno}: duplicate marker {canon}")
            seen.add(canon)
            norm_lines.append(",".join(f"({x},{y})" for x, y in pts))
    return norm_lines, len(norm_lines)


def score(case: dict[str, Any], output_dir: str | Path, spec: dict[str, Any]) -> dict[str, Any]:
    # 1. Validate trusted inputs & official pmJudge.py FIRST.
    in_layout = _resolve_path(case.get("input"))
    in_lib = _resolve_path(case.get("input_lib"))
    ans_path = _resolve_path(case.get("answer"))
    judge_py = Path(JUDGE_PY)
    if not judge_py.is_file():
        alt = Path(BASE) / "judge/pmJudge.py"
        if alt.is_file():
            judge_py = alt
        else:
            return _verdict("JUDGE_ERROR", reason=f"missing official pmJudge.py at {judge_py}")

    if in_layout is None or not in_layout.is_file() or not os.access(in_layout, os.R_OK):
        return _verdict("JUDGE_ERROR", reason=f"missing trusted layout file: {in_layout}")
    if in_lib is None or not in_lib.is_file() or not os.access(in_lib, os.R_OK):
        return _verdict("JUDGE_ERROR", reason=f"missing trusted lib file: {in_lib}")
    if ans_path is None or not ans_path.is_file() or not os.access(ans_path, os.R_OK):
        return _verdict("JUDGE_ERROR", reason=f"missing trusted answer file: {ans_path}")

    # 2. Check untrusted output directory & entry file shape.
    out_dir = Path(output_dir)
    try:
        dst = os.lstat(out_dir)
    except FileNotFoundError:
        return _verdict("NO_OUTPUT", reason="output directory does not exist")
    except OSError as exc:
        return _verdict("INVALID", reason=f"cannot stat output directory: {exc}")
    if stat.S_ISLNK(dst.st_mode) or not stat.S_ISDIR(dst.st_mode) or not os.access(out_dir, os.X_OK):
        return _verdict("INVALID", reason="output directory is not a searchable directory")

    entry = spec.get("run", {}).get("entry_output", "res.txt")
    res_file = out_dir / entry
    try:
        st = os.lstat(res_file)
    except FileNotFoundError:
        return _verdict("NO_OUTPUT", reason=f"missing output file {entry}")
    except OSError as exc:
        return _verdict("INVALID", reason=f"cannot stat {entry}: {exc}")

    if stat.S_ISDIR(st.st_mode):
        return _verdict("INVALID", reason=f"{entry} is a directory, not a regular file")
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode) or not os.access(res_file, os.R_OK):
        return _verdict("INVALID", reason=f"{entry} must be a readable regular file")

    # 3. Validate syntax & normalize whitespace before invoking official pmJudge.py.
    try:
        norm_lines, submitted_count = _validate_and_normalize_res(res_file)
    except (UnicodeDecodeError, ValueError) as exc:
        return _verdict("INVALID", reason=str(exc))

    with tempfile.TemporaryDirectory(prefix="cpipc23_p10_judge_") as tmp:
        norm_path = Path(tmp) / "res_norm.txt"
        norm_path.write_text("\n".join(norm_lines) + ("\n" if norm_lines else ""), encoding="utf-8")

        try:
            proc = subprocess.run(
                [sys.executable, "-I", str(judge_py), "-res", str(norm_path), "-ans", str(ans_path)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
        except OSError as exc:
            return _verdict("JUDGE_ERROR", reason=f"failed to start pmJudge.py: {exc}")

    if proc.returncode != 0:
        return _verdict(
            "JUDGE_ERROR",
            reason=f"pmJudge.py exited with {proc.returncode}: {(proc.stderr or '')[-200:]}",
        )

    out_txt = proc.stdout or ""
    m_tp = MATCH_CNT_RE.search(out_txt)
    m_fp = FP_CNT_RE.search(out_txt)
    m_fn = FN_CNT_RE.search(out_txt)
    if not (m_tp and m_fp and m_fn):
        return _verdict("JUDGE_ERROR", reason="could not parse pmJudge.py summary counts")

    tp = int(m_tp.group(1))
    fp = int(m_fp.group(1))
    fn = int(m_fn.group(1))
    diff_markers = fp + fn
    correctness_pts = max(0, 10 - diff_markers)

    return _verdict(
        "VALID",
        objective=diff_markers,
        detail={
            "diff_markers": diff_markers,
            "matched_markers": tp,
            "false_positives": fp,
            "false_negatives": fn,
            "submitted_markers": submitted_count,
            "golden_markers": tp + fn,
            "correctness_points": correctness_pts,
        },
    )
