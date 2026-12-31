"""Scoring adapter for ICCAD 2024 Problem C -- scalable logic gate sizing."""
import json
import math
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile

_HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = (os.environ.get("EDA_BENCH_EVIDENCE")
        or os.path.dirname(os.path.dirname(_HERE)))
BASE = os.environ.get("ICCAD24C_BASE") or os.path.join(ROOT, "work/bench/iccad2024c")

JUDGE = os.path.join(os.path.dirname(_HERE), "judges", "iccad2024c")
DRIVER = os.path.join(JUDGE, "drive_evaluation.py")

# The judge's OpenROAD is the contest's own: bingyuew/OpenROAD at the pin of the
# contest repository, cde1403ce897, which carries the contest's fork of OpenSTA.
# The dependency archive holds it beside the shared build that the other OpenROAD
# tasks use; the task's asset catalog pins every file of it.
OPENROAD = os.environ.get("OPENROAD", "/opt/eda-benchmark/host-tools/openroad-iccad2024c")
OPENROAD_BINARY = os.path.join(OPENROAD, "bin", "openroad")


def _err(status, detail):
    return dict(status=status, objective=None, legal=None,
                spec_constraint_valid=None, detail=detail)


def sizing_summary(path, current):
    """Count listed instances and detect a net change from their DEF cells.

    An incomplete comparison cannot decide whether the sizing changes a cell.
    Leave unknown instances and malformed rows to the official reader. Keep
    only real instance names so the memory for the sets depends on the design.
    """
    seen, changed = set(), set()
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                fields = line.split(None, 2)
                if len(fields) < 2 or fields[0] not in current:
                    return None
                name, cell = fields[:2]
                seen.add(name)
                if cell == current[name]:
                    changed.discard(name)
                else:
                    changed.add(name)
    except (UnicodeDecodeError, MemoryError):
        return None
    return len(seen), bool(changed)


def def_masters(def_path):
    """Current library cell of each instance, from the DEF's COMPONENTS."""
    import bz2
    found = {}
    opener = bz2.open if def_path.endswith(".bz2") else open
    expected = None
    with opener(def_path, "rt", encoding="utf-8") as f:
        section = False
        for line in f:
            if line.startswith("COMPONENTS"):
                section = True
                expected = int(line.split()[1])
            elif line.startswith("END COMPONENTS"):
                break
            elif section and line.lstrip()[:1] == "-":
                # `- <instance> <master> + SOURCE ...`; the first line of a
                # component statement always carries both names.
                p = line.split()
                if len(p) >= 3:
                    found[p[1]] = p[2]
    if len(found) != expected:
        raise ValueError(f"expected {expected} DEF components, read {len(found)}")
    return found


# Stages of the post-validity flow whose failure the contest counts against
# the submission. Only legalisation is pinned by a toy run (see the module
# docstring, section 5); a routing failure stays an infrastructure failure
# until a toy shows it is caused by the sizing.
SUBMISSION_FAULT_STAGES = {"legalization"}
_FLOW_TOOL_STAGE = {"DPL": "legalization", "GRT": "global_routing"}
_FLOW_ERROR = re.compile(r"\[(ERROR|CRITICAL) ([A-Z]+)-([0-9]+)\] (.*)")


def flow_error_lines(text):
    """The flow's own `[ERROR DPL-....]`/`[ERROR GRT-....]` lines, verbatim."""
    lines = []
    for line in (text or "").splitlines():
        m = _FLOW_ERROR.match(line.strip())
        if m and m.group(2) in _FLOW_TOOL_STAGE:
            lines.append(line.strip())
    return lines


def flow_stage(lines):
    """The flow stage named by the first error line, or None."""
    if not lines:
        return None
    return _FLOW_TOOL_STAGE.get(_FLOW_ERROR.match(lines[0]).group(2))


def flow_failure_verdict(stage, errors, error):
    """`INVALID` for a flow failure the submission caused, else None.

    Legalization runs after `check_validity()` accepts the sizing. The caller
    handles faults with a different or unknown stage.
    """
    if stage not in SUBMISSION_FAULT_STAGES:
        return None
    reason = "\n".join(errors) or error or "the flow stopped with an error"
    return dict(status="INVALID", objective=None, legal=False,
                spec_constraint_valid=False,
                detail=dict(kind="flow_failed", stage=stage, reason=reason,
                            official_check_validity=True,
                            note="Every cell swap passed the equivalence check, "
                                 "but the sized design could not be legalised: "
                                 "the resized gates no longer fit. Resize fewer "
                                 "gates or use smaller cells. The contest counts "
                                 "this as a failed case."))


def drive(openroad, driver, base, design, size, budget, env):
    """Run the contest's driver, keeping its phase even if no verdict survives."""
    with tempfile.TemporaryDirectory(prefix="iccad2024c-verdict-") as verdicts:
        res_path = Path(verdicts) / ".eval.json"
        timed_out = False
        try:
            # -exit: no interactive prompt after the script. -no_init: no .openroad
            # file. -threads 8: the organiser's eight CPU threads on four cores for the
            # evaluation (its Q&A 38 and 47); faster than one wherever it was measured.
            p = subprocess.run(
                [openroad, "-python", "-exit", "-no_init", "-threads", "8", driver,
                 "--base", base, "--design", design,
                 "--size", size, "--result", str(res_path)],
                capture_output=True, text=True, errors="replace", timeout=budget, env=env, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            timed_out, p = True, None
        phase_path = res_path.with_suffix(".phase")
        phase = phase_path.read_text(encoding="ascii") if phase_path.is_file() else "setup"
        try:
            verdict = json.loads(res_path.read_text(encoding="utf-8")) if not timed_out else None
        except (FileNotFoundError, ValueError):
            verdict = None
        return timed_out, p, verdict if isinstance(verdict, dict) else None, phase


READ_CONTROL_S = 90
CONTROL_INSTANCE = "__EDA_ICCAD2024C_CONTROL__"


def _control(design, current, budget, env):
    """The same design and the same evaluation on a sizing the official reader refuses: `(gave, words)`."""
    name = CONTROL_INSTANCE
    while name in current:
        name += "_"
    expected = f'Error: Instance "{name}" not found.'
    try:
        with tempfile.TemporaryDirectory(prefix="iccad2024c-control-") as folder:
            answer = Path(folder) / "control.size"
            answer.write_text(f"{name} INVx1_ASAP7_75t_R\n", encoding="utf-8")
            timed_out, _, verdict, _ = drive(OPENROAD_BINARY, DRIVER, BASE, design, str(answer),
                                             min(READ_CONTROL_S, budget), env)
    except OSError as error:
        return False, f"could not run control: {error}"
    if verdict and verdict.get("verdict") == "REJECTED" and verdict.get("reason") == expected:
        return True, f"the reader refused the control sizing ({expected})"
    if timed_out:
        return False, f"the control sizing was not read within {min(READ_CONTROL_S, budget)} s"
    return False, "the control sizing got another verdict than the reader's refusal"


def failed_read(design, current, budget, env, reason):
    """A same-case refusal confirms the loader and official reader work."""
    gave, control = _control(design, current, budget, env)
    if gave:
        return dict(status="INVALID", objective=None, legal=False, spec_constraint_valid=False,
                    detail=dict(kind="evaluation_failed", stage="reading_output", reason=reason, control=control))
    return _err("JUDGE_ERROR", f"official output read stopped: {reason}; {control}")


def score(case, output_dir, spec):
    design = case.get("design") or case["id"]
    design_dir = os.path.join(BASE, "design", design)
    def_path = _design_def(design_dir, design)
    for path in (def_path, os.path.join(design_dir, design + ".sdc")):
        if not os.path.isfile(path) or not os.access(path, os.R_OK):
            return _err("JUDGE_ERROR", f"required case input is missing or unreadable: {os.path.basename(path)}")
    try:
        current = def_masters(def_path)
    except (OSError, ValueError) as error:
        return _err("JUDGE_ERROR", f"cannot read the design's DEF components: {error}")

    entry = spec["run"]["entry_output"]
    out = os.path.join(output_dir, entry)
    try:
        info = os.lstat(out)
    except FileNotFoundError:
        return _err("NO_OUTPUT", f"submission wrote no {entry}")
    except PermissionError as error:
        return dict(status="INVALID", objective=None, legal=False,
                    spec_constraint_valid=False,
                    detail=f"cannot read {entry}: {error.strerror or error}")
    except OSError as error:
        return _err("JUDGE_ERROR", f"cannot inspect the submitted {entry}: {error}")
    # One regular file is the output. A directory, a pipe or a link there is
    # the submission's doing, as the sealed judge answers it; reading it
    # raised, and the sealed judge recorded that against the judge.
    if not stat.S_ISREG(info.st_mode):
        return dict(status="INVALID", objective=None, legal=False,
                    spec_constraint_valid=False,
                    detail=f"{entry} {'is a directory' if stat.S_ISDIR(info.st_mode) else 'is not a regular file'}; "
                           f"the judge reads one regular file named {entry}")
    if info.st_size == 0:
        # A *sparse* answer is legal (contest Q&A 30a): omitted instances keep
        # their DEF master. An *empty* answer is the degenerate case -- it
        # changes nothing, and the judge would score the unmodified input.
        # That is not a solution, so it is refused here. This is a
        # zero-change rule, not a completeness rule; see the module docstring.
        return dict(status="INVALID", objective=None, legal=False,
                    spec_constraint_valid=False,
                    detail="submitted .size file is empty (no gate is "
                           "resized); the official check_validity() accepts "
                           "it and then scores the unmodified design")
    try:
        summary = sizing_summary(out, current)
    except PermissionError:
        return dict(status="INVALID", objective=None, legal=False,
                    spec_constraint_valid=False,
                    detail=f"cannot read the submitted {entry}")
    except OSError as error:
        return _err("JUDGE_ERROR", f"error accessing the submitted {entry}: {error}")

    # An answer that changes no master is the untouched design (module
    # docstring, section 1). Measured before this check existed: a file naming
    # one instance's current cell came back VALID with score 0.0.
    if summary is not None and not summary[1]:
        return dict(status="INVALID", objective=None, legal=False,
                    spec_constraint_valid=False,
                    detail=f"submitted .size file changes no gate ({summary[0]} "
                           f"line(s), each naming the cell its instance already "
                           f"has); the official check_validity() accepts it and "
                           f"then scores the unmodified design")

    # No completeness check, in either direction. A sparse answer is the
    # contest's stated format: omitted instances keep their DEF master (Q&A
    # 30a), and measured on the staged reference, an 18,073-line sparse answer
    # reproduces the 27,553-line anchor digit for digit. Requiring a total
    # assignment would have been a rule this benchmark invented, not the
    # contest's.
    #
    # Nor is there an upper bound: an answer naming an instance the design does
    # not have is refused by the contest's own `check_validity()`
    # (`Instance "NOSUCH" not found.`), so refusing it here would only move the
    # rejection earlier while discarding the official evidence for it.

    # The contest limits the evaluation of a .size file to two hours and counts
    # one that has not finished as a failed case. Final statement, p.6: "we will
    # set a two-hour limit for evaluating the .size file"; its Q&A: "you must
    # still manage to complete the evaluation process within the 2-hour limit"
    # and "required us to stop evaluation after 7200s. There is no log to trace,
    # so it's just a timeout".
    budget = spec["limits"]["judge_time_s"]
    env = dict(os.environ)
    # The driver runs in the contest's OpenROAD and its own interpreter, as the
    # contest's README ran its scripts (`openroad -python evaluation.py`). That
    # interpreter takes nothing from this one: the variables it would read are
    # removed, and the first entry of its path is the script's own directory,
    # the judge's, never the submission's.
    for name in ("PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP", "PYTHONINSPECT", "PYTHONUSERBASE"):
        env.pop(name, None)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONNOUSERSITE"] = "1"
    env["PYTHONUTF8"] = "1"
    try:
        timed_out, p, r, phase = drive(OPENROAD_BINARY, DRIVER, BASE, design, out, budget, env)
    except OSError as error:
        return _err("JUDGE_ERROR", f"could not run the evaluation: {error}")
    if timed_out:
        if phase not in {"reading_output", "after_validity"}:
            return _err("JUDGE_TIMEOUT", f"evaluation setup exceeded {budget} s before the official output read")
        # The contest's failed case, not a judge failure. The whole evaluation
        # gets the limit, not only the routing: with every gate moved to its
        # strongest master, a naive answer, the contest's legaliser alone had
        # not finished after 90 minutes on three designs (measured). Filing this
        # against the judge would void the cohort for a property of the answer.
        return dict(status="INVALID", objective=None, legal=False,
                    spec_constraint_valid=False,
                    detail=dict(kind="evaluation_time_limit", limit_s=budget,
                                note=f"The evaluation did not finish within the "
                                     f"contest's limit of {budget} s, so the design "
                                     "counts as a failed case. The time goes to "
                                     "legalising and routing the sized design; a "
                                     "sizing that moves very many gates to larger "
                                     "cells takes the longest."))
    if r is None:
        # The driver died without a verdict. A flow error line can only have
        # been written after `check_validity()` accepted the file, so that is
        # the sizing's doing; anything else is not charged to the model.
        lines = flow_error_lines(p.stdout)
        verdict = flow_failure_verdict(flow_stage(lines), lines, None) if lines else None
        if verdict is not None:
            return verdict
        tail = ((p.stdout or "") + (p.stderr or "")).strip()[-600:]
        if phase == "reading_output":
            return failed_read(design, current, budget, env, tail or f"driver exited {p.returncode}")
        return _err("JUDGE_ERROR", f"driver produced no result: {tail}")

    if r.get("verdict") == "FAILED":
        # The flow stopped after the official check accepted every swap
        # (module docstring, section 5).
        verdict = flow_failure_verdict(r.get("stage"), r.get("flow_errors") or [],
                                       r.get("error"))
        if verdict is not None:
            return verdict
        if r.get("stage") == "reading_output":
            return failed_read(design, current, budget, env, r.get("error") or "no message")
        return _err("JUDGE_ERROR", f"flow stopped at {r.get('stage')}: "
                    + ("; ".join(r.get("flow_errors") or [])
                       or r.get("error") or "no message"))

    if r.get("verdict") == "REJECTED":
        # `check_validity()` refused it: an illegal cell swap or an unknown
        # instance. That is the contest's own equivalence check, so it is a
        # submission problem, not a judge failure.
        return dict(status="INVALID", objective=None, legal=False,
                    spec_constraint_valid=False,
                    detail=dict(kind="rejected", reason=r.get("reason"),
                                official_check_validity=False))

    score_value = r.get("score")
    if r.get("verdict") != "ACCEPTED" or type(score_value) not in (float, int):
        return _err("JUDGE_ERROR", f"driver produced no score: {r}")
    if summary is None:
        return dict(status="INVALID", objective=None, legal=False, spec_constraint_valid=False,
                    detail="could not verify that the submitted .size changes at least one gate")
    printed = {name: r.get(name) for name in ("tns", "slew", "cap", "leakage", "score")}
    if any(type(value) not in (int, float) for value in printed.values()):
        return _err("JUDGE_ERROR", "driver produced an incomplete metrics report")
    if any(not math.isfinite(value) for value in printed.values()):
        # The official function printed a cost that is not a number: a
        # violation sum that is infinite or undefined. Such an answer cannot be
        # ranked, and the cohort comparison refuses a non-finite quantity for
        # the whole cohort. The quantities come from the sized design, so the
        # answer is a failed case of the model, not a judge failure.
        return dict(status="INVALID", objective=None, legal=False,
                    spec_constraint_valid=False,
                    detail=dict(kind="unmeasurable_cost", official_check_validity=True,
                                printed={name: value if math.isfinite(value) else str(value)
                                         for name, value in printed.items()},
                                note="The official evaluation gives this sizing a cost that is not a "
                                     "finite number, so the design counts as a failed case."))

    detail = dict(
        kind="accepted",
        # The contest's own measured quantities. Durable; the aggregate below
        # is not the contest's ranking score.
        official_metrics=dict(
            tns_ns=r["tns"], slew_violation_ns=r["slew"],
            load_violation_ff=r["cap"], leakage_delta_uw=r["leakage"],
            entries=summary[0], instances=len(current),
        ),
        # What the shipped evaluation.py computes on this one run (module
        # docstring, section 4). Not the contest score: that is relative to a
        # field of entrants.
        evaluator_score=score_value,
        evaluator_score_is_official=False,
        official_check_validity=True,
        judge_runtime_s=r.get("runtime_s"),
    )
    return dict(status="VALID", objective=score_value, legal=True,
                spec_constraint_valid=True, detail=detail)


def _design_def(design_dir, design):
    """The design's DEF: `<design>.def`, or its bzip2 form when only that is staged."""
    plain = os.path.join(design_dir, design + ".def")
    packed = plain + ".bz2"
    return packed if not os.path.exists(plain) and os.path.exists(packed) else plain
