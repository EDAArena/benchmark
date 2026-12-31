"""Record CPIPC 2025 Problem 4's verdict and native metrics."""
import importlib.util
import os

_HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.environ.get("EDA_BENCH_EVIDENCE") or os.path.dirname(os.path.dirname(_HERE))
JUDGE_PY = os.path.join(os.path.dirname(_HERE), "judges", "cpipc2025_p04", "judge.py")
_loader = importlib.util.spec_from_file_location(
    "cpipc2025_p04_judgment", os.path.join(os.path.dirname(JUDGE_PY), "judgment.py"))
judgment = importlib.util.module_from_spec(_loader)
_loader.loader.exec_module(judgment)
verdict_record = judgment.verdict_record


def score(case, output_dir, spec):
    output = os.path.join(output_dir, spec["run"]["entry_output"])
    base = case.get("base")
    if base and not os.path.isabs(base):
        base = os.path.join(ROOT, base)
    budget = case.get("judge_time_s") or spec.get("limits", {}).get("judge_time_s")
    budget = None if budget is None else int(budget)
    return judgment.evaluate(JUDGE_PY, os.path.abspath(case["input"]), output, base, budget, final=True)
