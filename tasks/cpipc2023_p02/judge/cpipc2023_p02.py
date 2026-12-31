"""Scoring adapter for CPIPC 2023 Problem 2 -- FPGA K-LUT technology mapping."""
import json
import os
import stat
import subprocess
import sys
import tempfile

_HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = (os.environ.get("EDA_BENCH_EVIDENCE")
        or os.path.dirname(os.path.dirname(_HERE)))
BASE = os.environ.get("CPIPC23P2_BASE") or os.path.join(ROOT, "work/bench/cpipc2023_p02")
JUDGE = os.path.join(os.path.dirname(_HERE), "judges", "cpipc2023_p02")
JUDGE_PY = os.path.join(JUDGE, "judge.py")
CONTROL_S = 45


def _err(status, detail):
    return dict(status=status, objective=None, legal=None,
                spec_constraint_valid=None, detail=detail)


def _judge_module():
    """The judge's tool-free code, imported so that no checker is needed for it."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("cpipc2023_p02_judge", JUDGE_PY)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _refused(r):
    """The verdict for a judge result that is not ACCEPTED, or None if it is.

    One mapping for every caller. A REJECTED result is the submission's own
    defect -- malformed LUTs, wrong ports, a loop, or an output that could not
    be proven equal -- and none of those becomes JUDGE_ERROR.
    """
    verdict = r.get("verdict")
    if verdict == "REJECTED":
        return dict(status="INVALID", objective=None, legal=False,
                    spec_constraint_valid=False,
                    detail=dict(kind="rejected", reason=r.get("reason"),
                                equivalence=r.get("equivalence"),
                                problems=r.get("problems")))
    if verdict in {"JUDGE_ERROR", "JUDGE_TIMEOUT"}:
        return _err(verdict, r.get("reason", "judge reported an error"))
    if verdict != "ACCEPTED":
        return _err("JUDGE_ERROR", f"unexpected judge verdict: {r}")
    return None


def _judge(aig, netlist, budget, wait, ref=None):
    with tempfile.TemporaryDirectory(prefix="cpipc23-verdict-") as folder:
        res_path = os.path.join(folder, ".eval.json")
        read_marker = os.path.join(folder, "reading-netlist")
        cmd = [sys.executable, "-I", JUDGE_PY, "--aig", aig, "--netlist", netlist,
               "--result", res_path, "--read-marker", read_marker]
        if budget is not None:
            cmd += ["--timeout", str(budget)]
        if ref:
            cmd += ["--ref", ref]

        def unfinished(status, reason):
            if os.path.exists(read_marker):
                return reason
            return dict(verdict=status, reason=f"judge failed before reading {os.path.basename(netlist)}: {reason}")

        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=wait)
        except subprocess.TimeoutExpired:
            return unfinished("JUDGE_TIMEOUT", f"did not finish within its {wait} s")
        if p.returncode or not os.path.exists(res_path):
            tail = ((p.stdout or "") + (p.stderr or "")).strip()[-600:]
            return unfinished("JUDGE_ERROR", f"ended without a verdict, exit status {p.returncode}: {tail}")
        try:
            with open(res_path, encoding="utf-8") as f:
                result = json.load(f)
            if not isinstance(result, dict):
                raise ValueError("expected a JSON object")
            return result
        except (OSError, ValueError) as exc:
            return unfinished("JUDGE_ERROR", f"ended without a verdict: its result cannot be read ({exc})")


def _control_netlist(aig):
    """A minimal netlist for this AIG, or None when its interface cannot be read.

    Every port of the AIG, by name when the AIG has port symbols and by position
    otherwise, and every output `1'b0`. It passes every tool-free check, and the
    engine proves it (an AIG whose outputs are all 0) or refuses it as not
    equivalent; either way it gives its verdict.
    """
    judge = _judge_module()
    try:
        _graph, counts, names = judge.trusted_aiger(aig)
        if names is None:
            names = [[f"i{k}" for k in range(counts[0])], [f"o{k}" for k in range(counts[1])]]
    except (OSError, ValueError, IndexError):
        return None
    inputs, outputs = names

    def escaped(name):
        return "\\" + name + " "

    return "".join(["module top (", ", ".join(map(escaped, inputs + outputs)), ");\n",
                    *("  input %s;\n" % escaped(name) for name in inputs),
                    *("  output %s;\n" % escaped(name) for name in outputs),
                    *("  assign %s= 1'b0;\n" % escaped(name) for name in outputs),
                    "endmodule\n"])


def _control(aig, budget=CONTROL_S):
    """The same judge on a netlist of this AIG's ports with every output `1'b0`: `(gave_verdict, words)`."""
    text = _control_netlist(aig)
    if text is None:
        return False, "could not run: the AIG's ports cannot be read"
    with tempfile.TemporaryDirectory(prefix="cpipc23-control-") as folder:
        path = os.path.join(folder, "mapped.v")
        with open(path, "w", encoding="utf-8") as out:
            out.write(text)
        outcome = _judge(aig, path, budget, budget + 15)
    if isinstance(outcome, str):
        return False, outcome
    verdict = outcome.get("verdict")
    if verdict == "ACCEPTED":
        return True, "proved a netlist of this AIG's ports with every output 1'b0 equivalent"
    if verdict == "REJECTED" and outcome.get("reason") == "not_equivalent":
        return True, "refused a netlist of this AIG's ports with every output 1'b0 as not equivalent"
    if verdict == "JUDGE_TIMEOUT":
        return False, f"did not finish within its {budget} s ({outcome.get('reason')})"
    return False, f"gave no verdict ({verdict}: {outcome.get('reason')})"


def _engine_failed(r):
    """A judge record that says the equivalence engine gave no verdict on the netlist.

    These are the failures the judge reports after it read the netlist and the
    AIG: the engine did not finish, could not be run, or printed neither
    sentence. A fault of the AIG (`cannot read trusted AIG`) is not among them.
    """
    return r.get("verdict") in {"JUDGE_ERROR", "JUDGE_TIMEOUT"} and str(r.get("reason", "")).startswith("equivalence")


def _words(outcome, budget):
    """What went wrong on the submission's netlist, for the record."""
    if isinstance(outcome, str):
        head, sep, tail = outcome.partition(": ")
        return f"the judge {head} on this netlist{sep}{tail}"
    if outcome.get("reason") == "equivalence_timeout":
        # The time the judge gave its engine is in its record: the organiser's limit when there is one.
        limit = (outcome.get("equivalence") or {}).get("seconds", budget)
        return f"equivalence not proven: the engine (yosys-abc cec) did not finish within the judge's {limit} s"
    return f"equivalence not proven: the engine (yosys-abc cec) gave no verdict ({outcome.get('reason')})"


def score(case, output_dir, spec):
    entry = spec["run"]["entry_output"]
    out = os.path.join(output_dir, entry)
    try:
        mode = os.lstat(out).st_mode
    except FileNotFoundError:
        return _err("NO_OUTPUT", f"submission wrote no {entry}")
    except PermissionError as exc:
        return dict(status="INVALID", objective=None, legal=False,
                    spec_constraint_valid=False,
                    detail=f"cannot read {entry}: {exc.strerror}")
    if not stat.S_ISREG(mode):
        return dict(status="INVALID", objective=None, legal=False,
                    spec_constraint_valid=False,
                    detail=f"{entry} {'is a directory' if stat.S_ISDIR(mode) else 'is not a regular file'}; "
                           f"the judge reads one regular file named {entry}")

    aig = case.get("input")
    if not aig:
        design = case.get("design") or case["id"]
        aig = os.path.join(BASE, "design", design, design + ".aig")
    ref = os.path.join(os.path.dirname(aig), "ref_qor.txt")
    if not os.path.isfile(JUDGE_PY):
        return _err("JUDGE_ERROR", "cannot find the LUT evaluator judge.py")

    budget = case.get("judge_time_s", spec.get("limits", {}).get("judge_time_s"))
    outcome = _judge(aig, out, budget, None if budget is None else budget + 60, ref if os.path.exists(ref) else None)
    if isinstance(outcome, str) or _engine_failed(outcome):
        words = _words(outcome, budget)
        gave, control = _control(aig)
        if gave:
            return dict(status="INVALID", objective=None, legal=False,
                        spec_constraint_valid=False,
                        detail=dict(kind="rejected", reason=words, stage="equivalence",
                                    equivalence=outcome.get("equivalence") if isinstance(outcome, dict) else None,
                                    problems=None, control=f"the same judge {control}"))
        return _err("JUDGE_TIMEOUT" if control.startswith("did not finish") else "JUDGE_ERROR",
                    f"{words}; the same judge on a netlist of this AIG's ports with every output 1'b0 {control}")
    r = outcome

    refused = _refused(r)
    if refused is not None:
        return refused

    area, depth = r.get("area"), r.get("depth")
    if area is None or depth is None:
        return _err("JUDGE_ERROR", f"judge returned no area/depth: {r}")
    metrics = dict(lut_count=area, logic_depth=depth)
    detail = dict(kind="accepted", official_metrics=metrics,
                  equivalence=dict(proved=r.get("equivalence", {}).get("proved"), engine="abc cec"))
    return dict(status="VALID", objective=None, objectives=metrics, legal=True,
                spec_constraint_valid=True, detail=detail)
