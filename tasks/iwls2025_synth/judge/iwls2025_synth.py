"""Pass the sealed iwls2025_synth case to the exact-simulation evaluator used in development."""
from importlib.util import module_from_spec, spec_from_file_location
import os
from pathlib import Path

_HERE = Path(__file__).resolve().parent
ROOT = Path(os.environ.get("EDA_BENCH_EVIDENCE") or _HERE.parent.parent)
BASE = Path(os.environ.get("IWLS2025_SYNTH_BASE") or ROOT / "work/bench/iwls2025_synth")

_source = spec_from_file_location("iwls2025_synth_case_evaluator",
                                  _HERE.parent / "judges/iwls2025_synth/score.py")
evaluator = module_from_spec(_source)
_source.loader.exec_module(evaluator)


def score(case, output_dir, spec):
    design = case.get("design") or case["id"]
    raw_in = case.get("input")
    if raw_in and os.path.isabs(str(raw_in)):
        truth = Path(raw_in)
    elif raw_in and (Path(ROOT) / str(raw_in)).is_file():
        truth = Path(ROOT) / str(raw_in)
    else:
        truth = Path(BASE) / "truth" / (design + ".truth")
    limits = spec.get("limits", {})
    return evaluator.score_file(
        truth,
        design,
        Path(output_dir) / spec["run"]["entry_output"],
        file_budget=limits.get("judge_time_s", evaluator.FILE_TIME_S),
    )
