"""Common output verdict and process supervision for scoring and feedback."""
import importlib.util
import json
import os
import stat
import subprocess
import sys
import tempfile

CONTROL_S = 600


def _err(status, detail):
    return dict(status=status, objective=None, legal=None,
                spec_constraint_valid=None, detail=detail)


def _unproven(r):
    """Points the organiser's equivalence flow left unproven, or None.

    Only a payload that says so counts: `equivalence.proved` false and an
    integer `equivalence.unproven`. A JUDGE_ERROR without it is a tool that
    delivered no verdict and stays a JUDGE_ERROR."""
    equivalence = r.get("equivalence")
    if isinstance(equivalence, dict) and equivalence.get("proved") is False \
            and type(equivalence.get("unproven")) is int:
        return equivalence["unproven"]
    return None


def _proved(r):
    """A development proof must cover every equivalence point."""
    equivalence = r.get("equivalence")
    return (isinstance(equivalence, dict) and equivalence.get("proved") is True
            and type(equivalence.get("unproven")) is int
            and equivalence["unproven"] == 0
            and equivalence.get("stage") in ("official", "lut_local"))


def verdict_record(r):
    """Separate rejected submissions, budget expiry and infrastructure failures."""
    verdict = r.get("verdict")
    unproven = _unproven(r)
    if verdict == "JUDGE_ERROR" and unproven is not None and unproven > 0:
        verdict = "REJECTED"
        r = dict(r, reason=r.get("reason") or "equivalence not proven")
    if verdict == "REJECTED":
        # The submission's own defect, whichever of the layers caught it.
        # `score_exit` is -11 when the organiser's scorer segfaulted on a
        # removed original GTP instance; that crash is theirs, the removal is
        # the submission's.
        detail = dict(kind="rejected", reason=r.get("reason"),
                      unproven=unproven,
                      unproven_points=list(r.get("unproven_points") or []),
                      map_failed=r.get("map_failed"),
                      score_exit=r.get("score_exit"),
                      equivalence=r.get("equivalence"),
                      counterexample=r.get("counterexample"),
                      tool_error=r.get("tool_error"))
        if r.get("stage"):
            detail["stage"] = r["stage"]
            detail["control"] = r.get("control")
        if r.get("stage") == "equivalence" or unproven is not None:
            detail["equivalence_exit"] = r.get("equivalence_exit")
            detail["judge_elapsed_s"] = r.get("elapsed_s")
            detail["metrics"] = r.get("metrics")
        return dict(status="INVALID", objective=None, legal=False,
                    spec_constraint_valid=False, detail=detail)
    if verdict == "JUDGE_TIMEOUT":
        detail = f"judge ran out of budget at {r.get('stage')}"
        if r.get("reason"):
            detail += f": {r['reason']}"          # the judge's own failure and its control's
        return _err("JUDGE_TIMEOUT", detail)
    if verdict == "JUDGE_ERROR":
        return _err("JUDGE_ERROR", dict(reason=r.get("reason"),
                                        tool_error=r.get("tool_error")))
    if verdict != "ACCEPTED":
        return _err("JUDGE_ERROR", f"unexpected judge verdict: {r}")

    cost = r.get("cost")
    if type(cost) is not int or cost <= 0:
        return _err("JUDGE_ERROR", f"judge accepted without a cost: {r}")
    if not _proved(r):
        # An ACCEPTED is scored only with a complete proof of the evaluation program.
        return _err("JUDGE_ERROR", "judge accepted without a complete proof of equivalence: "
                    + json.dumps(r.get("equivalence"), ensure_ascii=False, default=str)[:400])

    m = r.get("metrics") or {}
    detail = dict(
        kind="accepted",
        # The four numbers the contest's cost is built from, then the cost
        # and the ratio. All reproducible from one submission plus the case's
        # base file; the geometric mean over cases is not computed here.
        official_metrics=dict(cost=cost, max_level=m.get("max_level"),
                              num_of_luts=m.get("num_of_luts"),
                              num_of_pins=m.get("num_of_pins"),
                              base_cost=r.get("base_cost"), ratio=r.get("ratio")),
        ratio_formula=r.get("ratio_formula"),
        official_score=None,
        official_score_note=("the contest's task score is 100 * geomean of the "
                             "per-case ratio over all cases; it is computed "
                             "over the whole case set, not per record"),
        equivalence=r.get("equivalence"),
        judge_elapsed_s=r.get("elapsed_s"),
    )
    return dict(status="VALID", objective=cost, legal=True,
                spec_constraint_valid=True, detail=detail)


def _run_judge(judge, design, output, base, budget, wait, final, prefix="cpipc25p4-verdict-"):
    """Run judge.py in a subprocess and return its verdict or the reason it gave none.

    `budget` is the judge's deadline in seconds, the organiser's limit on the evaluation where one is stated, or
    None for none (no `--timeout` is given); the judge is waited for `wait` seconds, or to its end when that is
    None.
    """
    with tempfile.TemporaryDirectory(prefix=prefix) as folder:
        res_path = os.path.join(folder, "verdict.json")
        marker = res_path + ".output-started"
        cmd = [sys.executable, "-I", judge, "--design", design, "--output", output,
               "--base", base, "--result", res_path]
        if budget is not None:
            cmd += ["--timeout", str(budget)]
        if final:
            cmd.append("--final")
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=wait)
        except subprocess.TimeoutExpired:
            return f"did not finish within its {wait} s", "", os.path.isfile(marker), True
        except OSError as exc:
            return "could not be started", str(exc), False, False
        tail = ((p.stdout or "") + (p.stderr or "")).strip()[-600:]
        started = os.path.isfile(marker)
        if p.returncode or not os.path.isfile(res_path):
            return f"ended without a verdict, exit status {p.returncode}", tail, started, False
        try:
            with open(res_path, encoding="utf-8") as f:
                r = json.load(f)
        except (OSError, ValueError, MemoryError) as exc:
            return "ended without a verdict, its own verdict file unreadable", str(exc), started, False
        if not isinstance(r, dict):
            return "ended without a verdict, its verdict file has the wrong shape", tail, started, False
        return r


def _trusted_problem(judge, design, base):
    """What the judge needs before anything is decided about the output: None, or the words of what it lacks."""
    if not os.path.isfile(judge):
        return None                                      # the run below says that the judge is missing
    loader = importlib.util.spec_from_file_location("cpipc25p4_trusted_inputs", judge)
    module = importlib.util.module_from_spec(loader)
    try:
        loader.loader.exec_module(module)
        if not callable(getattr(module, "resolve_tools", None)) or not callable(getattr(module, "read_base", None)):
            return None                                  # not this judge: nothing is known of what it needs
        module.resolve_tools()
        if module.read_base(base) is None:
            return f"cannot read a positive base cost from the base file of {os.path.basename(design)}"
    except OSError as exc:
        return str(exc)
    except (ImportError, SyntaxError) as exc:
        return f"the judge cannot be loaded: {exc}"
    return None


def evaluate(judge, design, output, base, budget, *, final):
    """Evaluate one output for either public feedback or scoring."""
    if not base or not os.path.isfile(base):
        return _err("JUDGE_ERROR", f"base cost file not staged for {os.path.basename(design)}")
    if not os.path.isfile(design):
        return _err("JUDGE_ERROR", f"input design not staged for {os.path.basename(design)}")
    problem = _trusted_problem(judge, design, base)
    if problem is not None:
        return _err("JUDGE_ERROR", problem)
    try:
        mode = os.lstat(output).st_mode
    except FileNotFoundError:
        return _err("NO_OUTPUT", f"submission wrote no {os.path.basename(output)}")
    except (PermissionError, NotADirectoryError) as exc:
        return verdict_record(dict(verdict="REJECTED", reason="the output file cannot be read",
                                   tool_error=str(exc), stage="output"))
    if not stat.S_ISREG(mode):
        return verdict_record(dict(verdict="REJECTED", reason="the output must be a regular file",
                                   stage="output"))
    # Past the deadline allow 120 s of grace for the judge's control and
    # `CONTROL_S` for the adapter's; without a deadline the judge is waited for to its end.
    wait = None if budget is None else budget + 120 + CONTROL_S
    outcome = _run_judge(judge, design, output, base, budget, wait, final)
    if isinstance(outcome, dict):
        return verdict_record(outcome)

    what, said, started, timed_out = outcome
    words = f"the judge {what}" + (f": {said}" if said else "")
    if not started or (timed_out and not final):
        return _err("JUDGE_TIMEOUT" if timed_out else "JUDGE_ERROR", words)

    gave, control_words, control_timeout = _control(judge, design, base)
    if gave:
        return verdict_record(dict(verdict="REJECTED", reason=words, stage="judge", control=control_words))
    return _err("JUDGE_TIMEOUT" if control_timeout else "JUDGE_ERROR",
                f"{words}; the same judge on the design as the output: {control_words}")


def _control(judge, design, base, budget=CONTROL_S):
    """The same judge on the design as the output: `(gave_verdict, words, did_not_finish)`.

    The original design is unmapped. A rejection confirms the scorer can read it.
    """
    outcome = _run_judge(judge, design, design, base, budget, budget + 120, final=True, prefix="cpipc25p4-control-")
    if isinstance(outcome, dict):
        verdict = outcome.get("verdict")
        gave = verdict == "REJECTED" or (verdict == "ACCEPTED" and _proved(outcome))
        return gave, f"{verdict} -- {outcome.get('reason')}", verdict == "JUDGE_TIMEOUT"
    what, said, _, timed_out = outcome
    return False, what + (f": {said}" if said else ""), timed_out
