"""Scoring adapter for CPIPC 2025 Problem 3 -- layout net tracing."""
import json
import os
import subprocess
import sys
import tempfile

_HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = (os.environ.get("EDA_BENCH_EVIDENCE")
        or os.path.dirname(os.path.dirname(_HERE)))
JUDGE_PY = os.path.join(os.path.dirname(_HERE), "judges", "cpipc2025_p03", "judge.py")

# Each case is one rule file; the contest awards a sub-question 20 correctness
# points and takes one off per differing piece, not below zero.
CORRECTNESS_POINTS = 20
CONTROL_S = 300


def _err(status, detail):
    return dict(status=status, objective=None, legal=None,
                spec_constraint_valid=None, detail=detail)


def _run_judge(answer, result, budget, wait, prefix="cpipc25p3-verdict-"):
    """The judge on `result`: its record, or `(what went wrong, the judge's last words)`.

    `budget` is the checker's deadline in seconds or None for none; the judge is waited for `wait` seconds, or to its
    end when that is None. What went wrong is that it did not finish within `wait` seconds, or that it ended
    without a verdict: it died, or its verdict file is missing or unreadable. The judge writes that file where
    this function puts it, never into the submission's output directory.
    """
    with tempfile.TemporaryDirectory(prefix=prefix) as folder:
        res_path = os.path.join(folder, "verdict.json")
        # `--final`: the budget is the task's own `judge_time_s`, that of the sealed scoring, so a checker that does
        # not finish within it fails the result. The task's `devscore` gives no deadline and leaves the flag out.
        cmd = [sys.executable, "-I", JUDGE_PY, "--answer", answer, "--result", result, "--out", res_path]
        if budget is not None:
            cmd += ["--timeout", str(budget)]
        cmd.append("--final")
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=wait)
        except subprocess.TimeoutExpired:
            return f"did not finish within its {wait} s", ""
        except OSError as exc:
            return dict(verdict="JUDGE_ERROR", reason=f"could not start judge: {exc}")
        tail = ((p.stdout or "") + (p.stderr or "")).strip()[-600:]
        try:
            if not os.path.exists(res_path):
                return f"ended without a verdict, exit status {p.returncode}", tail
            with open(res_path, encoding="utf-8") as f:
                r = json.load(f)
        except (OSError, ValueError, MemoryError) as exc:
            return "ended without a verdict, its own verdict file unreadable", f"{type(exc).__name__}: {exc}"
        if p.returncode or not isinstance(r, dict):
            return f"ended without a verdict, exit status {p.returncode}", tail
        return r


def _control(answer, budget=CONTROL_S):
    """The same judge on the answer replayed as the result: `(gave_verdict, words)`."""
    # The mounted answer can be a symlink to a release asset. The wrapper's
    # regular-file requirement is for submissions, so replay the asset itself.
    answer = os.path.realpath(answer)
    outcome = _run_judge(answer, answer, budget, budget + 60, prefix="cpipc25p3-control-")
    if isinstance(outcome, dict):
        verdict = outcome.get("verdict")
        diffs = outcome.get("diffs")
        if verdict == "ACCEPTED" and type(diffs) is int and diffs == 0:
            return True, f"{verdict}, 0 differing piece(s)"
        if verdict == "JUDGE_TIMEOUT":
            return False, f"did not finish: {outcome.get('reason')}"
        return False, f"gave no verdict ({verdict}: {outcome.get('reason')})"
    what, said = outcome
    return False, what + (f": {said}" if said else "")


def score(case, output_dir, spec):
    entry = spec["run"]["entry_output"]
    out = os.path.join(output_dir, entry)
    answer = case.get("answer")
    answer = os.path.join(ROOT, answer) if answer and not os.path.isabs(answer) else answer
    if not answer or not os.path.exists(answer):
        return _err("JUDGE_ERROR", f"official answer not staged for {case['id']}")

    budget = case.get("judge_time_s", spec.get("limits", {}).get("judge_time_s"))
    if budget is None:
        outcome = _run_judge(answer, out, None, None)
    else:
        budget = int(budget)
        outcome = _run_judge(answer, out, budget, budget + 360)
    if not isinstance(outcome, dict):
        what, said = outcome
        words = f"the judge {what} on this result" + (f": {said}" if said else "")
        gave, control = _control(answer)
        if gave:
            return dict(status="INVALID", objective=None, legal=False,
                        spec_constraint_valid=False,
                        detail=dict(kind="rejected", reason=words, stage="judge",
                                    checker_score=None, layers=None, empty_layers=None,
                                    checker_output=None, control=f"the same judge on the answer replayed "
                                                                 f"as the result: {control}"))
        return _err("JUDGE_TIMEOUT" if control.startswith("did not finish") else "JUDGE_ERROR",
                    f"{words}; the same judge on the answer replayed as the result {control}")
    r = outcome

    verdict = r.get("verdict")
    if verdict == "NO_OUTPUT":
        return _err("NO_OUTPUT", f"submission wrote no {entry}")
    if verdict == "REJECTED":
        detail = dict(kind="rejected", reason=r.get("reason"),
                      checker_score=r.get("score"),
                      layers=r.get("layers"), empty_layers=r.get("empty_layers"),
                      checker_output=(r.get("checker_output") or "")[-200:])
        if r.get("stage"):
            detail["stage"] = r["stage"]
            detail["control"] = r.get("control")
        return dict(status="INVALID", objective=None, legal=False,
                    spec_constraint_valid=False, detail=detail)
    if verdict == "JUDGE_TIMEOUT":
        return _err("JUDGE_TIMEOUT", r.get("reason"))
    if verdict == "JUDGE_ERROR":
        return _err("JUDGE_ERROR", dict(reason=r.get("reason"),
                                        checker_output=r.get("checker_output")))
    if verdict != "ACCEPTED":
        return _err("JUDGE_ERROR", f"unexpected judge verdict: {r}")

    diffs = r.get("diffs")
    if type(diffs) is not int or diffs < 0:
        return _err("JUDGE_ERROR", f"judge accepted without a diff count: {r}")

    layers = r.get("layers") or {}
    detail = dict(
        kind="accepted",
        official_metrics=dict(
            diff_pieces=diffs,
            correctness_points=max(0, CORRECTNESS_POINTS - diffs),
            correctness_points_formula=f"max(0, {CORRECTNESS_POINTS} - diff_pieces)",
            checker_score=r.get("score"),
            layers_passed=sum(1 for v in layers.values() if v.get("verdict") == "pass"),
            layers_total=len(layers),
            performance_points=None),
        official_score=None,
        official_score_note=("the contest's correctness points are reproduced per "
                             "sub-question; its 40 performance points are a rank "
                             "among fully correct teams and do not exist for one "
                             "submission. Compare solver_runtime_s among records "
                             "with diff_pieces == 0."),
        layers=layers,
        judge_elapsed_s=r.get("elapsed_s"),
    )
    return dict(status="VALID", objective=diffs, legal=True,
                spec_constraint_valid=True, detail=detail)
