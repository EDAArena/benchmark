"""Pass the sealed IWLS case to the same evaluator used by development feedback."""
from importlib.util import module_from_spec, spec_from_file_location
import os
from pathlib import Path

_HERE = Path(__file__).resolve().parent
ROOT = Path(os.environ.get("EDA_BENCH_EVIDENCE") or _HERE.parent.parent)
BASE = Path(os.environ.get("IWLS26_BASE") or ROOT / "work/bench/iwls2026_synth")

_source = spec_from_file_location("iwls2026_case_evaluator",
                                  _HERE.parent / "judges/iwls2026_synth/score.py")
evaluator = module_from_spec(_source)
_source.loader.exec_module(evaluator)


def score(case, output_dir, spec):
    design = case.get("design") or case["id"]
    truth = case.get("input") or BASE / "truth" / (design + ".truth")
    # `judge_time_s` is the organiser's limit on one file's equivalence check (60 s, the `--timeout 60` of their
    # scoring script). For the case as a whole the organiser states no limit and the judge sets none: a deadline
    # of its own, 700 s read from `judge_case_time_s`, was the benchmark's.
    limits = spec.get("limits", {})
    return evaluator.score_directory(truth, design, Path(output_dir) / spec["run"]["entry_output"],
                                     file_budget=limits.get("judge_time_s", evaluator.FILE_TIME_S))
