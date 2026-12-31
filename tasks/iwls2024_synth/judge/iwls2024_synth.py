"""Pass the sealed IWLS 2024 case to the same exact-simulation evaluator used in development."""
from importlib.util import module_from_spec, spec_from_file_location
import os
from pathlib import Path

_HERE = Path(__file__).resolve().parent
ROOT = Path(os.environ.get("EDA_BENCH_EVIDENCE") or _HERE.parent.parent)
BASE = Path(os.environ.get("IWLS24_BASE") or ROOT / "work/bench/iwls2024_synth")

_source = spec_from_file_location("iwls2024_case_evaluator",
                                  _HERE.parent / "judges/iwls2024_synth/score.py")
evaluator = module_from_spec(_source)
_source.loader.exec_module(evaluator)


def score(case, output_dir, spec):
    design = case.get("design") or case["id"]
    truth = case.get("input") or BASE / "truth" / (design + ".truth")
    limits = spec.get("limits", {})
    return evaluator.score_file(
        truth,
        design,
        Path(output_dir) / spec["run"]["entry_output"],
        file_budget=limits.get("judge_time_s", evaluator.FILE_TIME_S),
    )
