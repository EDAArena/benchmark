"""ICCAD 2017 Problem C (Multi-Deck Standard Cell Legalization) scoring adapter.

Verifies trusted case inputs (`tech.lef`, `cells_modified.lef`, `placed.def`,
`placement.constraints`) and `eval_iccad2017c.py` first, validates output shape
on `legalized.def`, enforces all hard LEF/DEF 5.8 legalization constraints, and
computes the benchmark's direct HPWL base cost. Cohort scoring applies S_t.
"""

import importlib.util
import math
import os
import stat
import sys


ROOT = "/opt/eda-benchmark/evidence"
BASE = os.path.join(ROOT, "work/bench/iccad2017c")
EVAL = os.path.join(BASE, "eval_iccad2017c.py")

REQUIRED_CASE_FILES = (
    "tech.lef",
    "cells_modified.lef",
    "placed.def",
    "placement.constraints",
)


def _err(status, detail, objective=None):
    return dict(
        status=status,
        objective=objective,
        legal=None,
        spec_constraint_valid=None,
        detail=detail,
    )


def _invalid(detail):
    return dict(
        status="INVALID",
        objective=None,
        legal=False,
        spec_constraint_valid=False,
        detail=detail,
    )


def _resolve_dir(raw):
    if not raw:
        return None
    if os.path.isdir(raw):
        return raw
    if not os.path.isabs(raw):
        for prefix in (ROOT, os.path.dirname(os.path.dirname(os.path.dirname(BASE)))):
            cand = os.path.join(prefix, raw)
            if os.path.isdir(cand):
                return cand
    return None


def _load_evaluator(eval_path):
    old_bc = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec = importlib.util.spec_from_file_location("iccad2017c_eval_mod", eval_path)
        if spec is None or spec.loader is None:
            raise RuntimeError(f"Unable to load evaluator from {eval_path}")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        sys.dont_write_bytecode = old_bc


def score(case, output_dir, spec):
    # 1. Verify trusted inputs FIRST (before touching contestant output)
    if not EVAL or not os.path.isfile(EVAL) or not os.access(EVAL, os.R_OK):
        return _err("JUDGE_ERROR", f"Evaluator script missing or unreadable: {EVAL}")

    raw_in = case.get("input") or os.path.join(BASE, "cases", case["id"])
    case_dir = _resolve_dir(raw_in)
    if not case_dir:
        return _err("JUDGE_ERROR", f"Trusted benchmark directory missing: {raw_in}")

    for req in REQUIRED_CASE_FILES:
        fpath = os.path.join(case_dir, req)
        if not os.path.isfile(fpath) or not os.access(fpath, os.R_OK):
            return _err("JUDGE_ERROR", f"Trusted benchmark file missing or unreadable: {fpath}")

    try:
        eval_mod = _load_evaluator(EVAL)
    except Exception as exc:
        return _err("JUDGE_ERROR", f"Failed to load evaluator {EVAL}: {exc}")

    # 2. Validate contestant output shape
    entry = spec.get("run", {}).get("entry_output", "legalized.def")
    out_path = os.path.join(output_dir, entry)

    try:
        st = os.lstat(out_path)
    except FileNotFoundError:
        if os.path.isdir(output_dir) and not os.access(output_dir, os.X_OK):
            return _invalid(f"Output directory {output_dir!r} is not searchable")
        return _err("NO_OUTPUT", f"Missing output file {entry}")
    except PermissionError:
        return _invalid(f"Output path {entry!r} cannot be inspected (unsearchable parent)")
    except OSError as exc:
        return _invalid(f"Cannot stat output {entry!r}: {exc}")

    if not stat.S_ISREG(st.st_mode):
        shape = "is a directory" if stat.S_ISDIR(st.st_mode) else "is not a regular file"
        return _invalid(f"Output {entry!r} {shape}")
    if not os.access(out_path, os.R_OK):
        return _invalid(f"Output {entry!r} is not readable")
    if st.st_size == 0:
        return _invalid(f"Output {entry!r} is empty")

    # 3. Run LEF/DEF legality verification & Section VII scoring
    try:
        res = eval_mod.evaluate_case(case_dir, out_path)
    except Exception as exc:
        return _err("JUDGE_ERROR", f"Unexpected evaluator failure: {exc}")

    if not res.get("ok"):
        return _invalid(res.get("error") or "Illegal DEF placement")

    total = res.get("total_score")
    if total is None or not math.isfinite(float(total)) or float(total) < 0.0:
        return _err("JUDGE_ERROR", f"Non-finite legalization score: {total!r}")

    total_f = float(total)
    return dict(
        status="VALID",
        objective=round(total_f, 6),
        legal=True,
        spec_constraint_valid=True,
        s_am=round(float(res["s_am"]), 6),
        s_mm=round(float(res["s_mm"]), 6),
        s_hpwl=round(float(res["s_hpwl"]), 6),
        s_v=round(float(res["s_v"]), 6),
        avg_disp_rows=round(float(res["avg_disp_rows"]), 6),
        max_disp_rows=round(float(res["max_disp_rows"]), 6),
        hpwl_gp_dbu=round(float(res["hpwl_gp_dbu"]), 2),
        hpwl_lg_dbu=round(float(res["hpwl_lg_dbu"]), 2),
        edge_spacing_violations=int(res["edge_spacing_violations"]),
        util_bin_violations=int(res["util_bin_violations"]),
        pin_access_violations=int(res["pin_access_violations"]),
        max_bin_utilization=round(float(res["max_bin_utilization"]), 6),
        detail=(
            f"score={total_f:.6f} (S_am={res['s_am']:.4f}, S_mm={res['s_mm']:.4f}, "
            f"S_hpwl={res['s_hpwl']:.4f}, S_v={res['s_v']:.4f})"
        ),
    )
