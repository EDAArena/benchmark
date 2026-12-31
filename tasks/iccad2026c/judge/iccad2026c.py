"""Scoring adapter for ICCAD 2026 Problem C -- FloorSet SoC floorplanning.

Place a set of rectangular blocks, under hard and soft constraints, so that a
multi-objective cost is as small as possible. **Lower is better.** The cost is

    Cost = (1 + 0.5*(HPWL_gap + Area_gap)) * exp(2*V_rel) * max(0.7, R^0.3)
         = 10.0 if any hard constraint is violated

and the case total is an exponentially weighted mean over the case's sizes.
`known_objective` records the value the contest calls "perfect": 1.0000.

## Why this adapter is not thin

The three earlier tasks whose evaluator ignored something (ICCAD 2024 A,
ICCAD 2023 B, ISPD 2026) each had one hole. This one has four, and two of them
are structural rather than accidental.

### 1. An empty submission scores a perfect 1.000000

`ContestEvaluator.evaluate()` takes the block count from the *submission*:

    positions = optimizer.solve(...)
    ...
    block_count = len(positions)          # inside evaluate_solution()

Every hard-constraint loop is `for i in range(block_count)`, so returning `[]`
makes all three checks run zero times. `n_soft` is computed from
`target_constraints[:0]`, so `violations_relative` is 0/1. `hpwl_total` and
`bbox_area` are 0, so both gaps are -1, `max(0, gap)` clamps them to 0, and the
quality factor is exactly 1. Measured, on the real validation set:

    empty list        cost 1.000000  feasible=True   <- the ideal score
    one block         cost 1.000000  feasible=True
    ground truth      cost 1.090849  feasible=True
    all blocks at (0,0), correct areas  cost 10.0  feasible=False

So the empty submission *beats the ground-truth layout*. Both the `--evaluate`
path and the `--score` re-scoring path return Total Score 1.0000 for a
positions list of length zero.

`--validate` does catch it -- it runs the optimizer on a dummy 5-block case and
checks `len(result) == 5`. But the dummy case is the *only* case it exercises,
so a solver that returns five blocks for `block_count == 5` and `[]` otherwise
passes `--validate` and then scores 1.0000 on all 100 real cases. Measured with
the real CLI: `--validate` -> PASSED, `--evaluate -t 0` -> Total Score 1.0000.

The adapter therefore refuses any submission whose coordinate count is not the
case's block count. This is the whole reason the adapter exists.

### 2. A feasible solution of arbitrary quality is capped at 10.0 - 1e-6

`compute_cost` returns `min(quality * violation * runtime, M_PENALTY - 1e-6)`.
A first-fit placement that violates no hard constraint -- but has gaps above
800% -- measured `cost = 10.000000` after rounding, i.e. indistinguishable from
`M` to four decimals. The contest's claim that "any feasible solution scores
better than an infeasible one" is true only to within 1e-6. The adapter
reports this; it does not try to correct it, because a correction would be our
own scoring rule and not the contest's.

### 3. The official interface runs the submission inside the judge process

`_load_optimizer` does `spec.loader.exec_module(module)` and then calls
`solve()` in-process. The submission therefore has the judge's own imports,
its `sys.path`, and the ability to read the validation dataset directly. The
contest's answer to this is a disqualification clause for reverse-engineering
the dataset generator -- a rule, not a check. The adapter does not run
`solve()` at all: the submission is an executable that reads a case file and
writes coordinates. See the task YAML.

### 4. The shipped reference solvers cannot produce a feasible solution

`optimizer_template.py` (B*-tree SA) and `iccad2026_evaluate.SimulatedAnnealing
Optimizer` are both provided as starting points. Measured on case n021:

    optimizer_template.py     feasible=False  cost 10.0
    built-in SA (20k iters)   feasible=False  cost 10.0  (75 s)

Neither handles overlap removal at all -- the built-in SA counts overlaps into
its objective and never enforces zero. There is consequently no official
baseline to reproduce; the anchor used here is the ground-truth layout, which
the evaluator scores 1.0908 / 1.0540 / 1.1268 on n021 / n050 / n120.

### What is trusted and what is re-derived

The hard-constraint verdict, the HPWL and area numbers, and the soft-violation
counts all come from the official `evaluate_solution`, imported from the frozen
copy. The adapter supplies only: the coordinate-count check, a NaN/inf guard
(the official code raises `shapely.errors.GEOSException` on NaN, which the
official driver turns into `cost = 10.0` through its `except`), and the
block/extent sanity that keeps a degenerate layout from being reported as a
quality result.

Verdict vocabulary: `INVALID` means the submission broke a rule; `JUDGE_ERROR`
means the harness could not produce a verdict and must not be charged to the
submission.
"""
import importlib.util
import json
import math
import os
import stat
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = (os.environ.get("EDA_BENCH_EVIDENCE")
        or os.path.dirname(os.path.dirname(_HERE)))
BASE = os.environ.get("ICCAD2026C_BASE") or os.path.join(
    ROOT, "work/bench/iccad2026c")

# Imported lazily and cached: importing the official module pulls in torch,
# shapely and matplotlib, and doing that at adapter-import time would make
# every other task's gate pay for it.
_EVAL = None
_EVAL_ERROR = None


def _load_official():
    """Import the frozen official evaluator.

    Everything that decides legality and quality lives there. Re-implementing
    it would let our numbers drift from the contest's, which is exactly the
    failure the benchmark exists to avoid.
    """
    global _EVAL, _EVAL_ERROR
    if _EVAL is not None:
        return _EVAL
    if _EVAL_ERROR is not None:
        raise _EVAL_ERROR
    try:
        if BASE not in sys.path:
            sys.path.insert(0, BASE)
        spec = importlib.util.spec_from_file_location(
            "iccad2026_evaluate_frozen",
            os.path.join(BASE, "iccad2026_evaluate.py"))
        mod = importlib.util.module_from_spec(spec)
        sys.modules["iccad2026_evaluate_frozen"] = mod
        spec.loader.exec_module(mod)
        _EVAL = mod
    except Exception as e:                # noqa: BLE001 -- reported, not raised
        _EVAL_ERROR = RuntimeError(f"official evaluator unimportable: {e}")
        raise _EVAL_ERROR
    return _EVAL


def _err(status, detail, objective=None):
    return dict(status=status, objective=objective, legal=None,
                spec_constraint_valid=None, detail=detail)


NATIVE_METRICS = ("hpwl", "bbox_area", "soft_violation_ratio")


def invalid_native_metric(objectives):
    """Describe the first native metric that cannot be compared, or None.

    A metric is unusable when it is missing, not a number, not finite or
    negative. The returned detail is JSON-safe (non-finite floats are rendered
    as text, because the judge writes its verdict with `allow_nan=False`) and
    names the metric, so the row is reported as the submission's own INVALID
    result instead of a judge failure.

    Measured with the frozen evaluator on n021: the ground-truth layout gives
    hpwl 4.224009 and area 6955.0; the same layout with one block moved to
    x = 1e308 is "feasible" with bbox_area = inf. Twenty-seven other
    finite-input layouts (negative, zero and 1e-300 sizes, x + width
    overflowing to inf, 1e200 and 1e308 extents) all returned a verdict
    without raising. An unusable numeric metric is an INVALID result. If
    evaluation raises, run the same evaluator on a control for the same case.
    """
    unusable = [name for name in NATIVE_METRICS
                if name not in objectives
                or isinstance(objectives[name], bool)
                or not isinstance(objectives[name], (int, float))
                or not math.isfinite(objectives[name])
                or objectives[name] < 0]
    if not unusable:
        return None
    name = unusable[0]
    value = objectives.get(name)
    shown = {key: (repr(item) if isinstance(item, float) and not math.isfinite(item) else item)
             for key, item in objectives.items()}
    return {
        "kind": "invalid_metric",
        "metric": name,
        "value": repr(value),
        "metrics": shown,
        "metrics_unusable": unusable,
        "reason": (f"the layout's {name} is {value!r} instead of a finite "
                   "non-negative number: a coordinate in floorplan.txt is too "
                   "large (keep x + width and y + height far below 1e308)"),
    }


def _read_positions(path, block_count=math.inf):
    """Parse one coordinate record per block, stopping at a definite refusal."""
    positions = []
    with open(path, encoding="utf-8", errors="replace") as f:
        for lineno, raw in enumerate(f, 1):
            comment = raw.find("#")
            line = raw if comment == -1 else raw[:comment]
            if not line or line.isspace():
                continue
            parts = line.replace(",", " ").split(maxsplit=4)
            if len(parts) != 4:
                count = len(parts) if len(parts) < 5 else "at least 5"
                return positions, [f"line {lineno}: expected 4 numbers, got {count}"]
            try:
                vals = [float(part) for part in parts]
            except ValueError:
                return positions, [f"line {lineno}: not numeric: {line[:60].strip()}"]
            for value in vals:
                if not math.isfinite(value):
                    return positions, [f"line {lineno}: non-finite value {value}"]
            x, y, w, h = vals
            if w <= 0 or h <= 0:
                return positions, [f"line {lineno}: width and height must be positive, got {w} and {h}"]
            right, top = x + w, y + h
            if not (math.isfinite(right) and right > x and math.isfinite(top) and top > y):
                return positions, [f"line {lineno}: the upper-right coordinates must be finite "
                                   "and strictly above the lower-left coordinates on both axes"]
            positions.append((x, y, w, h))
            if len(positions) > block_count:
                break
    return positions, []


_MANIFEST = None


def _load_manifest():
    """The per-case baselines live here, not in each case file.

    They are the ground-truth layout's HPWL and bounding-box area, taken from
    the contest's own labels by `_extract_baseline` at export time. Keeping
    them out of the case file the submission receives is deliberate: they are
    the denominator of both gaps.
    """
    global _MANIFEST
    if _MANIFEST is None:
        p = os.path.join(BASE, "cases", "_manifest.json")
        with open(p, encoding="utf-8") as f:
            _MANIFEST = {m["case_id"]: m for m in json.load(f)}
    return _MANIFEST


def _load_case(case, with_reference=True):
    cid = case.get("id")
    p = os.path.join(BASE, "cases", f"{cid}.json")
    if not os.path.exists(p):
        raise FileNotFoundError(f"case json missing: {p}")
    with open(p, encoding="utf-8") as f:
        data = json.load(f)
    if with_reference:
        try:
            data["baseline"] = _load_manifest()[cid]["baseline"]
        except KeyError as e:
            raise FileNotFoundError(f"case {cid} missing from cases/_manifest.json") from e
    return data


def _invalid(detail):
    return dict(status="INVALID", objective=None, legal=False,
                spec_constraint_valid=False, detail=detail)


def score(case, output_dir, spec):
    entry = spec["run"]["entry_output"]
    out = os.path.join(output_dir, entry)
    try:
        info = os.lstat(out)
    except FileNotFoundError:
        return _err("NO_OUTPUT", f"submission wrote no {entry}")
    except PermissionError as error:
        return _invalid(f"cannot inspect {entry}: {error}")
    except OSError as error:
        return _err("JUDGE_ERROR", f"cannot inspect {entry}: {error}")
    if not stat.S_ISREG(info.st_mode):
        shape = "is a directory" if stat.S_ISDIR(info.st_mode) else "is not a regular file"
        return _invalid(f"{entry} {shape}")

    native_only = (spec.get("scoring") or {}).get("type") == "multi_objective"
    try:
        data = _load_case(case, with_reference=not native_only)
        n = data["block_count"]
        evaluator = _load_official().evaluate_solution

        import torch

        area_target = torch.tensor(data["area_targets"], dtype=torch.float32)
        b2b = torch.tensor(data["b2b_connectivity"], dtype=torch.float32)
        p2b = torch.tensor(data["p2b_connectivity"], dtype=torch.float32)
        pins = torch.tensor(data["pins_pos"], dtype=torch.float32)
        cons = torch.tensor(data["constraints"], dtype=torch.float32)
        tpos_t = torch.tensor(data["target_positions"], dtype=torch.float32)
        tpos = [tuple(float(v) for v in row) for row in tpos_t.tolist()]
        baseline = {}
        if not native_only:
            baseline = dict(hpwl_baseline=data["baseline"]["hpwl"],
                            area_baseline=data["baseline"]["area"])
    except Exception as error:
        return _err("JUDGE_ERROR", f"cannot prepare evaluator for case: {type(error).__name__}: {error}")

    if info.st_size == 0:
        return _invalid("submitted coordinate file is empty")
    try:
        positions, problems = _read_positions(out, n)
    except FileNotFoundError:
        return _err("NO_OUTPUT", f"submission wrote no {entry}")
    except (PermissionError, IsADirectoryError, MemoryError) as error:
        return _invalid(f"cannot read {entry}: {type(error).__name__}: {error}")
    except OSError as error:
        return _err("JUDGE_ERROR", f"cannot read {entry}: {type(error).__name__}: {error}")

    if problems:
        return _invalid({"kind": "unparsable", "problems": problems, "n_problems": len(problems)})
    if len(positions) != n:
        return _invalid({"kind": "block_count_mismatch", "expected": n, "got": len(positions)})

    def evaluate(layout):
        result = evaluator(
            {"positions": layout}, baseline, cons,
            b2b, p2b, pins, area_target, tpos)
        if not isinstance(result.is_feasible, bool):
            raise ValueError("official evaluator returned no feasibility verdict")
        return result

    try:
        m = evaluate(positions)
    except Exception as error:
        failure = f"{type(error).__name__}: {error}"
        # The control only needs a feasibility verdict. Identical unit squares
        # give it a complete, finite layout without relying on an answer key.
        try:
            control = evaluate([(0.0, 0.0, 1.0, 1.0)] * n)
        except Exception as control_error:
            status = "JUDGE_TIMEOUT" if isinstance(error, TimeoutError) else "JUDGE_ERROR"
            return _err(status, f"official evaluator did not produce a verdict: {failure}; "
                        f"control also failed: {type(control_error).__name__}: {control_error}")
        return _invalid({"kind": "evaluation_failure", "reason": failure,
                         "control_feasible": control.is_feasible})

    detail = {
        "feasible": bool(m.is_feasible),
        "overlap_violations": int(m.overlap_violations),
        "area_violations": int(m.area_violations),
        "dimension_violations": int(m.dimension_violations),
        "boundary_violations": int(m.boundary_violations),
        "grouping_violations": int(m.grouping_violations),
        "mib_violations": int(m.mib_violations),
        "max_possible_violations": int(m.max_possible_violations),
        "violations_relative": round(float(m.violations_relative), 6),
        "block_count": n,
    }

    if not native_only:
        detail.update(hpwl_gap=round(float(m.hpwl_gap), 6),
                      area_gap=round(float(m.area_gap), 6))
    if not m.is_feasible:
        reasons = []
        if m.overlap_violations:
            reasons.append(f"{m.overlap_violations} overlapping block pair(s)")
        if m.area_violations:
            reasons.append(f"{m.area_violations} block(s) outside the 1% area tolerance")
        if m.dimension_violations:
            reasons.append(f"{m.dimension_violations} fixed/preplaced block(s) with a "
                           f"changed dimension or position")
        detail["reasons"] = reasons
        return _invalid(detail)

    if native_only:
        objectives = dict(hpwl=float(m.hpwl_total), bbox_area=float(m.bbox_area),
                          soft_violation_ratio=float(m.violations_relative))
        problem = invalid_native_metric(objectives)
        if problem is not None:
            # The evaluator returned a verdict and every input number came from
            # the submission's coordinate file (the parser refuses NaN and inf),
            # so an unusable metric is the layout's own doing. Reporting it as a
            # judge error turned one absurd coordinate into an infrastructure
            # failure of the whole task comparison.
            detail.update(problem)
            return _invalid(detail)
        # Only the native readings are defined on a single validation layout.
        return dict(status="VALID", objective=None, objectives=objectives, legal=True,
                    spec_constraint_valid=True, detail=detail)

    # A feasible solution. The official cost is capped just below 10.0, so a
    # genuinely poor but legal layout reports the same number to four decimals
    # as an infeasible one; say so in the record rather than let a reader infer
    # that the submission was rejected.
    cost = float(m.cost)
    if not math.isfinite(cost):
        return _err("JUDGE_ERROR", "official evaluator produced a nonfinite feasible cost")
    detail["cost_capped"] = cost > 9.99
    detail["cost_note"] = (
        "feasible, but the official formula caps a feasible cost at "
        "M-1e-6, so this is within 1e-6 of the infeasibility penalty"
        if cost > 9.99 else "feasible")
    return dict(status="VALID", objective=round(cost, 6), legal=True,
                spec_constraint_valid=True, detail=detail)
