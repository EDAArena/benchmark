#!/usr/bin/env python3
"""Score CPIPC 2025 Problem 4 with the contest Yosys distribution.

Check primitive instances and LUT parameters, use the contest resource
counts with EDA Arena's LUT1-aware depth for the cost,
and require equiv_status -assert after equiv_make -inames and equiv_simple.
The development-only --final option tries a LUT equivalence proof before
running the contest flow. Standard feedback uses Yosys directly.
If the tools fail on the submission, a control distinguishes a submission
failure from a judge failure. A feedback timeout gives no final verdict.
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import judgment
from netlist_rules import lut_inits_to_elaborate, lut_problem, mapping_cost, primitive_problem

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))          # <evidence>/benchmark
HOST_JUDGE_DIR = os.path.join(ROOT, "..", "work/bench/cpipc2025_p04/judge")

FAST_PATH_S = 8 * 3600
FAST_SHARE = 0.5
LUT_EQUIVALENCE_SHA256 = "fdbf3be9fc01f6cbac095880dccb1dcd93a4c69f11c097c7c3fc46345f7d3070"

# Allow the independent control to run after the submission deadline.
CONTROL_TIMEOUT_S = 600


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def resolve_tools():
    """(yosys, pango_lib.v, pango_sim.v) wherever this judge is running.

    In the agent's container the task's `devtool/` is mounted at `/devtool`;
    on the host the judge tree lives under `work/bench/`. The binary is the
    organiser's static x86-64 build, so no library path is needed.
    """
    override = os.environ.get("CPIPC25P4_JUDGE_DIR")
    for d in ([override] if override else []) + ["/devtool", HOST_JUDGE_DIR]:
        if d and os.path.isfile(os.path.join(d, "yosys")):
            yosys, lib, sim = (os.path.join(d, file) for file in ("yosys", "pango_lib.v", "pango_sim.v"))
            if not os.access(yosys, os.X_OK):
                raise FileNotFoundError("the CPIPC Yosys binary cannot be executed")
            for model in (lib, sim):
                if not os.path.isfile(model) or not os.access(model, os.R_OK):
                    raise FileNotFoundError(f"cannot read the CPIPC model {os.path.basename(model)}")
            return yosys, lib, sim
    raise FileNotFoundError("yosys build of CPIPC 2025 Problem 4 not found")


def run_yosys(yosys, script_text, cwd, log_name, timeout):
    """Run one script; return (rc, log_text, elapsed_s, timed_out)."""
    script = os.path.join(cwd, log_name[:-4] + ".ys")
    with open(script, "w") as f:
        f.write(script_text)
    log = os.path.join(cwd, log_name)
    t0 = time.monotonic()
    proc = subprocess.Popen([yosys, "-q", "-l", log, script], cwd=cwd,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.STDOUT, start_new_session=True)
    try:
        proc.wait(timeout=timeout)
        timed_out = False
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        proc.wait()
    rc = proc.returncode
    text = ""
    if os.path.exists(log):
        with open(log, errors="replace") as handle:
            text = handle.read()
    return rc, text, round(time.monotonic() - t0, 2), timed_out


def yosys_path(path):
    return json.dumps(os.fspath(path), ensure_ascii=False)


def readable(yosys, path):
    """Can yosys parse the file at all? (False, first error) or (True, None)."""
    d = tempfile.mkdtemp(prefix="cp25p4_read_")
    try:
        rc, log, _, _ = run_yosys(yosys, f"read_verilog -icells {yosys_path(path)}\n", d,
                                  "read.log", 600)
        if rc == 0:
            return True, None
        err = [l.strip() for l in log.splitlines() if "ERROR" in l]
        return False, (err[-1] if err else f"yosys exit {rc}")
    finally:
        shutil.rmtree(d, ignore_errors=True)


def read_cost(path):
    """The four integers `score` writes, or None."""
    if not os.path.exists(path):
        return None
    got = {}
    with open(path, errors="replace") as stream:
        for line in stream:
            m = re.match(r"\s*(cost|max_level|num_of_luts|num_of_pins)\s*:\s*(\d+)", line)
            if m:
                got[m.group(1)] = int(m.group(2))
    return got if len(got) == 4 else None


def score_step(yosys, design, output, cwd, timeout=None):
    """Run the organiser's scorer and keep its diagnostics and native numbers."""
    rc, log, dt, timed_out = run_yosys(
        yosys, f"score -before {yosys_path(design)} -after {yosys_path(output)} -out cost.txt\n",
        cwd, "score.log", timeout)
    failed = sorted(set(re.findall(r"MAP-FAILED due to (.*)", log)))
    return dict(rc=rc, log=log, elapsed_s=dt, timed_out=timed_out,
                cost=read_cost(os.path.join(cwd, "cost.txt")),
                map_failed=[f[:160] for f in failed[:12]])


def fast_step(yosys, lib, sim, top, design, output, budget, keep_gold=None):
    """Try a local proof and preserve the design dump for the control run."""
    sys.path.insert(0, HERE)
    import lut_equivalence
    work = tempfile.mkdtemp(prefix="lutlocal-", dir=os.environ.get("CPIPC25P4_WORK"))
    t0 = time.monotonic()
    try:
        r = lut_equivalence.FastEquivalence(yosys, sim, lib, top, work).run(
            design, output, time.time() + budget)
        gold = os.path.join(work, "gold.json")
        if keep_gold is not None and os.path.exists(gold):
            try:
                shutil.copy(gold, keep_gold)
            except OSError:                    # the control will read the design itself
                pass
    finally:
        shutil.rmtree(work, ignore_errors=True)
    r["elapsed_s"] = round(time.monotonic() - t0, 2)
    return r


EQUIV_HEAD = """
read_verilog -icells {sim}
read_verilog -lib -nooverwrite {lib}
read_verilog -icells {design}
hierarchy -top {top}
flatten
design -stash before_map
read_verilog -icells {sim}
read_verilog -lib -nooverwrite {lib}
read_verilog -icells {output}
hierarchy -top {top}
flatten
design -stash after_map
design -copy-from before_map -as gold A:top
design -copy-from after_map -as gate A:top
read_verilog -lib -nooverwrite {lib}
equiv_make -inames gold gate equiv
equiv_simple -v -nogroup
equiv_status -assert equiv
"""


def unproven_points(log_text, limit=12):
    """The equivalence points `equiv_status` reports as unproven in a yosys log.

    One readable name per point, at most `limit`. `equiv_status` prints one line
    per unproven cell, e.g.

        Unproven $equiv $auto$equiv_make.cc:294:find_same_wires$3: \\n2_gold \\n2_gate

    which names the wire `n2` on both sides; a line of another shape is kept as
    the log prints it.
    """
    points = []
    for m in re.finditer(r"^\s*Unproven \$equiv\s+\S+:\s*(.+?)\s*$", log_text, re.M):
        gold, _, gate = m.group(1).partition(" ")
        gold, gate = gold.lstrip("\\"), gate.lstrip("\\")
        if gold.endswith("_gold") and gate.endswith("_gate") and gold[:-5] == gate[:-5]:
            points.append(gold[:-5])
        else:
            points.append(m.group(1))
    return points[:limit]


def equivalence(yosys, design, output, lib, sim, top, cwd, timeout):
    """Use the contest script for both the candidate and the control."""
    script = EQUIV_HEAD.format(design=yosys_path(design), output=yosys_path(output),
                               lib=yosys_path(lib), sim=yosys_path(sim), top=top)
    rc, log, dt, timed_out = run_yosys(yosys, script, cwd, "equiv.log", timeout)
    r = dict(rc=rc, elapsed_s=dt, timed_out=timed_out, proved=False, unproven=None, stage="official")
    if rc == 0 and not timed_out and "Equivalence successfully proven!" in log:
        r["proved"] = True
        r["unproven"] = 0
        return r
    m = re.search(r"Found a total of (\d+) unproven \$equiv cells", log)
    if m:
        r["unproven"] = int(m.group(1))
        r["unproven_points"] = unproven_points(log)
        return r
    # Neither signature: the proof could not be set up or yosys died.
    r["error"] = [l.strip()[:200] for l in log.splitlines() if "ERROR" in l][-3:]
    return r


CONTROL_NETLIST = "a netlist of the design's ports with every output 1'b0"


def constant_output_netlist(dump, top):
    """`CONTROL_NETLIST`, from the design as the organiser's yosys wrote it (`write_json`).

    None when a port has no bits. A port whose bits are constants (an output the design ties to a
    value) is written as a port of that width like any other.
    """
    with open(dump, encoding="utf-8") as f:
        ports = json.load(f)["modules"][top].get("ports", {})
    header, declarations, assigns = [], [], []
    for name, port in ports.items():
        bits, offset = port["bits"], port.get("offset", 0)
        if not bits:
            return None
        width = len(bits)
        low, high = offset, offset + width - 1
        if port.get("upto"):
            low, high = high, low
        span = "[%d:%d] " % (high, low) if width > 1 else ""
        ident = name if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$]*", name) else "\\" + name + " "
        # The port list names the ports alone; a vector is declared once, with its direction, below.
        header.append(ident)
        declarations.append("  %s %s%s;" % (port["direction"], span, ident))
        if port["direction"] == "output":
            assigns += ["  assign %s%s = 1'b0;" % (ident, "[%d]" % index if width > 1 else "")
                        for index in range(offset, offset + width)]
    return "module %s (%s);\n%s\n%s\nendmodule\n" % (
        top, ", ".join(header), "\n".join(declarations), "\n".join(assigns))


def design_dump(yosys, lib, sim, top, design, cwd, timeout):
    """The design as the organiser's yosys reads it, for the control's ports; None when
    yosys cannot read it."""
    path = os.path.join(cwd, "control-gold.json")
    rc, _log, _, _ = run_yosys(
        yosys, f"read_verilog -icells {yosys_path(sim)}\nread_verilog -lib -nooverwrite {yosys_path(lib)}\n"
               f"read_verilog -icells {yosys_path(design)}\nhierarchy -top {top}\nwrite_json {yosys_path(path)}\n",
        cwd, "control-dump.log", timeout)
    return path if rc == 0 and os.path.exists(path) else None


def control(yosys, lib, sim, top, design, cwd, dump=None, timeout=CONTROL_TIMEOUT_S):
    where = os.path.join(cwd, "control")
    try:
        os.makedirs(where, exist_ok=True)
        if dump is None or not os.path.exists(dump):
            dump = design_dump(yosys, lib, sim, top, design, where, timeout)
        if dump is None:
            return False, "could not be set up: the design cannot be read"
        text = constant_output_netlist(dump, top)
        if text is None:
            return False, "could not be set up: a port of the design cannot be written as a port"
        netlist = os.path.join(where, "control.v")
        with open(netlist, "w", encoding="utf-8") as f:
            f.write(text)
        r = equivalence(yosys, design, netlist, lib, sim, top, where, timeout)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return False, f"could not be set up: {type(exc).__name__}: {exc}"
    if r["proved"]:
        return True, f"gave its verdict: proved {CONTROL_NETLIST} equivalent in {r['elapsed_s']} s"
    if r["unproven"] is not None:
        points = r["unproven"]
        return True, (f"gave its verdict: left {points} equivalence point{'s' if points != 1 else ''} of "
                      f"{CONTROL_NETLIST} unproven in {r['elapsed_s']} s")
    if r["timed_out"]:
        return False, f"did not finish within its {timeout} s"
    if r.get("error"):
        return False, "did not run: " + " | ".join(r["error"])
    return False, f"gave no verdict (exit {r['rc']})"


def score_control(yosys, design, cwd):
    where = os.path.join(cwd, "control-score")
    try:
        os.makedirs(where, exist_ok=True)
        s = score_step(yosys, design, design, where, CONTROL_TIMEOUT_S)
    except OSError as exc:
        return False, f"could not be set up: {exc}"
    if s["timed_out"]:
        return False, f"did not finish within its {CONTROL_TIMEOUT_S} s"
    if s["map_failed"]:
        return True, (f"gave its verdict: refused the design as the output in {s['elapsed_s']} s "
                      f"(MAP-FAILED due to {s['map_failed'][0]})")
    if s["rc"] == 0 and s["cost"] is not None:
        return True, f"gave its verdict: scored the design as the output, cost {s['cost']['cost']}, in {s['elapsed_s']} s"
    return False, f"gave no verdict (exit {s['rc']})"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--design", required=True)
    ap.add_argument("--output", required=True)
    ap.add_argument("--base", required=True)
    ap.add_argument("--result", required=True)
    ap.add_argument("--timeout", type=int, default=None,
                    help="the judge's deadline in seconds, the organiser's limit on the evaluation where they stated "
                         "one; omitted, no deadline and every tool runs to its end")
    ap.add_argument("--final", action="store_true",
                    help="try the LUT proof first and enforce a supplied timeout on this local check")
    ap.add_argument("--feedback", action="store_true",
                    help="return a development feedback record")
    a = ap.parse_args()

    def emit(**kw):
        with open(a.result, "w") as f:
            json.dump(kw, f, ensure_ascii=False)
        return 0

    if a.feedback:
        return emit(**judgment.evaluate(os.path.abspath(__file__), a.design, a.output, a.base,
                                        a.timeout, final=False))

    try:
        yosys, lib, sim = resolve_tools()
    except OSError as e:
        return emit(verdict="JUDGE_ERROR", reason=str(e))

    identity = {"judge_sha256": sha256_file(os.path.abspath(__file__))}

    module = os.path.join(HERE, "lut_equivalence.py")
    if not os.path.exists(module) or sha256_file(module) != LUT_EQUIVALENCE_SHA256:
        return emit(verdict="JUDGE_ERROR", reason="lut_equivalence.py is missing or is not "
                    "the file this judge was verified with", **identity)
    identity["lut_equivalence_sha256"] = LUT_EQUIVALENCE_SHA256

    design = os.path.abspath(a.design)
    output = os.path.abspath(a.output)
    top = module_name(design)
    base = read_base(a.base)
    if base is None:
        return emit(verdict="JUDGE_ERROR", reason=f"cannot read a positive base cost from {a.base}", **identity)
    if not os.path.isfile(design):
        return emit(verdict="JUDGE_ERROR", reason="input design is missing", **identity)

    deadline = None if a.timeout is None else time.monotonic() + a.timeout
    with tempfile.TemporaryDirectory(prefix="cp25p4_judge_") as d:
        def remaining():
            """Seconds to the deadline; None where there is none."""
            return None if deadline is None else deadline - time.monotonic()

        def read_shape(path, name, head="", elaborate=""):
            """`(modules, why, timed_out)`: the modules as yosys read them, or why it read none. `timed_out`: the
            reader was stopped at the judge's deadline, where there is one."""
            dump = os.path.join(d, name + ".json")
            rc, log, _, timed_out = run_yosys(
                yosys, head + f"read_verilog -icells {yosys_path(path)}\n"
                + elaborate + f"write_json {yosys_path(dump)}\n",
                d, name + ".log", remaining())
            if rc or timed_out:
                error = [line.strip()[:250] for line in log.splitlines() if "ERROR" in line]
                return None, (error[-1] if error else f"yosys exit {rc}"), timed_out
            try:
                with open(dump, encoding="utf-8") as handle:
                    return json.load(handle)["modules"], None, False
            except (OSError, ValueError, KeyError) as exc:
                return None, f"no readable netlist dump: {exc}", False

        def read_netlist(path, name, head=""):
            modules, why, timed_out = read_shape(path, name, head)
            if modules is None or top not in modules:
                return modules, why, timed_out
            cells = modules[top].get("cells", {})
            short_inits = list(lut_inits_to_elaborate(cells))
            if not short_inits:
                return modules, None, False

            # Use the declared LUT parameter width and Verilog's signedness for
            # the truth table. Keep the original pins for the named-pin rule.
            models = f"read_verilog -icells {yosys_path(sim)}\nread_verilog -lib -nooverwrite {yosys_path(lib)}\n"
            typed, why, timed_out = read_shape(path, name + "-typed", models, f"hierarchy -top {top}\n")
            if typed is None:
                return None, why, timed_out
            try:
                for instance in short_inits:
                    kind = typed[top]["cells"][instance]["type"]
                    cells[instance]["parameters"]["INIT"] = typed[kind]["parameter_default_values"]["INIT"]
            except KeyError as exc:
                return None, f"no elaborated LUT INIT: {exc}", False
            os.unlink(os.path.join(d, name + "-typed.json"))
            return modules, None, False

        source, why, timed_out = read_netlist(design, "control-gold", f"read_verilog -lib {yosys_path(lib)}\n")
        if source is None or top not in source:
            return emit(verdict="JUDGE_TIMEOUT" if timed_out else "JUDGE_ERROR", stage="input",
                        reason="input design cannot be read", tool_error=why, **identity)

        # The parent may use a control only for an otherwise unclassified
        # failure after this boundary. It owns both the marker and the result.
        with open(a.result + ".output-started", "w"):
            pass
        if not os.path.isfile(output) or os.path.getsize(output) == 0:
            return emit(verdict="REJECTED", reason="output netlist is missing, empty or not a file", **identity)
        mapped, why, timed_out = read_netlist(output, "mapped")
        if mapped is None:
            if timed_out and not a.final:
                # Stopped at a deadline that is not the final judge's: the judge's own time ran out, no verdict.
                return emit(verdict="JUDGE_TIMEOUT", stage="output", reason="output reader reached its deadline", **identity)
            return emit(verdict="REJECTED", stage="output", reason="output netlist cannot be read by yosys",
                        tool_error=why or "the reader did not finish before the judge's deadline", **identity)
        if top not in mapped:
            return emit(verdict="REJECTED", reason="output module is not named after the design",
                        expected_module=top, **identity)

        depth = {}
        problem = primitive_problem(source[top], mapped[top], source) or lut_problem(mapped[top].get("cells", {}), depth)
        del source, mapped
        os.unlink(os.path.join(d, "mapped.json"))
        if problem:
            return emit(verdict="REJECTED", stage="structure", reason=problem, **identity)

        score_budget = remaining()
        s = score_step(yosys, design, output, d, score_budget)
        gold = os.path.join(d, "control-gold.json")

        def failed(what, stage, tool_error=None, elapsed=None, lut_local=None, rc=None, equivalence=None,
                   deadline=False):
            """A tool gave no verdict on the output: try the independent control.

            From the moment the output is read, what happens to it is the submission's,
            unless the same tool gives no verdict on a control of the judge's own either.
            A verdict on the control fails the case (REJECTED, the stage named); none
            keeps the infrastructure verdict, both failures in the record.

            A deadline is the output's only when it is the final judge's (`--final`).
            Without the flag -- a deadline a development judge is given -- a tool that ran
            out of that time is `JUDGE_TIMEOUT`, as before the rule, and no control is run.
            Neither `devscore` nor the final scoring gives this judge one: the organiser
            states no limit on the evaluation.
            """
            if deadline and not a.final:
                return emit(verdict="JUDGE_TIMEOUT", stage=stage, metrics=s["cost"], elapsed_s=elapsed,
                            **identity)
            if stage == "score":
                gave, words = score_control(yosys, design, d)
                same = "the same `score` on the design as the output"
            else:
                gave, words = control(yosys, lib, sim, top, design, d, gold)
                same = f"the same flow on {CONTROL_NETLIST}"
            more = dict(metrics=s["cost"], elapsed_s=elapsed, tool_error=tool_error, rc=rc,
                        equivalence=equivalence, lut_local=lut_local, **identity)
            if stage == "score":
                more["score_exit"] = rc
            else:
                # How the organiser's flow ended (-9: killed, the memory limit sends SIGKILL), for the record: a
                # rejection at this step keeps it beside the seconds of the steps and the cost `score` computed.
                more["equivalence_exit"] = rc
            if gave:
                return emit(verdict="REJECTED", reason=what, stage=stage, control=words, **more)
            return emit(verdict="JUDGE_TIMEOUT" if words.startswith("did not finish") else "JUDGE_ERROR",
                        stage=stage, reason=f"{what}; {same} {words}", **more)

        if s["timed_out"]:
            return failed(f"the organiser's score command did not finish on the output within "
                          f"{score_budget:.0f} s", "score", deadline=True)
        if s["map_failed"]:
            # The diagnostic is decisive even when the scorer crashed before
            # writing a cost, as with a renamed original primitive.
            return emit(verdict="REJECTED", reason="map failed", map_failed=s["map_failed"],
                        score_exit=s["rc"], metrics=s["cost"], **identity)
        if s["cost"] is None or s["rc"] != 0:
            err = [line.strip()[:200] for line in s["log"].splitlines() if "ERROR" in line]
            return failed("the organiser's score command aborted on the output netlist", "score",
                          tool_error=err[-3:] or f"yosys exit {s['rc']}", rc=s["rc"])
        if s["cost"]["cost"] == 0:
            # No diagnostic line but a zero cost: `score` zeroed it for a
            # reason it did not print, so it is still a failed mapping.
            return emit(verdict="REJECTED", reason="map failed",
                        map_failed=["cost : 0"], metrics=s["cost"], **identity)
        s["cost"] = mapping_cost(s["cost"], depth["max_level"])

        # --final is the historical development CLI. The official flow
        # decides whenever this proof leaves an unresolved point.
        fast = dict(proved=False, disproof=None, stage="lut_local", elapsed_s=None, stats=None)
        if a.final:
            budget = FAST_PATH_S if a.timeout is None else max(60, min(FAST_PATH_S, FAST_SHARE * a.timeout))
            left = remaining()
            try:
                fast = fast_step(yosys, lib, sim, top, design, output, budget if left is None else min(budget, left))
            except Exception as e:
                fast = dict(proved=False, disproof=None, stage="lut_local", elapsed_s=0,
                            stats=dict(why=f"{e.__class__.__name__}: {str(e)[:160]}"))
            if fast.get("disproof"):
                return emit(verdict="REJECTED",
                            reason="output is not equivalent to the input",
                            counterexample=fast["disproof"],
                            equivalence=dict(proved=False, unproven=None, stage="lut_local",
                                             refuted=True, method=fast.get("stats")),
                            metrics=s["cost"], elapsed_s=dict(score=s["elapsed_s"], lut_local=fast["elapsed_s"]),
                            **identity)
            if fast.get("proved") is True and (fast.get("stats") or {}).get("points_unproven") == 0:
                # Every point the organiser's flow compares has a proof: the verdict the flow gives on this
                # netlist, without waiting for the flow.
                cost = s["cost"]["cost"]
                ratio = max(0.7, 1.0 + (base - cost) / base)
                return emit(verdict="ACCEPTED", cost=cost, metrics=s["cost"],
                            base_cost=base, ratio=round(ratio, 6),
                            ratio_formula="max(0.7, 1 + (base - cost) / base)",
                            equivalence=dict(proved=True, unproven=0, stage="lut_local"),
                            lut_local=fast.get("stats"),
                            elapsed_s=dict(score=s["elapsed_s"], lut_local=fast["elapsed_s"]), **identity)

        left = remaining()
        if left is not None and left <= 0:
            return failed("evaluation did not finish on the output before the deadline",
                          "equivalence", deadline=True)
        eq = equivalence(yosys, design, output, lib, sim, top, d, left)
        elapsed = dict(score=s["elapsed_s"], equivalence=eq["elapsed_s"])
        if a.final:
            elapsed["lut_local"] = fast["elapsed_s"]
        proof = dict(lut_local=fast.get("stats")) if a.final else {}   # what the proof left, where it ran
        if eq["timed_out"]:
            return failed(f"the organiser's equivalence flow did not finish on the output within {left:.0f} s",
                          "equivalence", elapsed=elapsed, lut_local=fast.get("stats") if a.final else None, rc=eq["rc"], deadline=True)
        stage = "equivalence"
        undecided = dict(proved=False, unproven=None, stage=eq["stage"])
        if eq.get("error") and eq["unproven"] is None:
            return failed("the organiser's equivalence flow did not run on the output", stage,
                          tool_error=eq["error"], elapsed=elapsed, lut_local=fast.get("stats") if a.final else None,
                          rc=eq["rc"], equivalence=undecided)
        if eq["unproven"] is None:
            # Neither signature in the log and no ERROR line: the tool said
            # nothing on this output.
            return failed("the organiser's equivalence flow gave no verdict on the output", stage,
                          elapsed=elapsed, lut_local=fast.get("stats") if a.final else None, rc=eq["rc"], equivalence=undecided)
        if not eq["proved"]:
            # The organiser's flow ran and left points unproven: its verdict,
            # and the contest's -- `EquivCheck` returns False and `GetRatio`
            # scores the case 0.6 (`run_designs.py`). The submission's, not
            # the benchmark's: filed as JUDGE_ERROR it was neither failed nor
            # scored and made the whole task unavailable.
            n = eq["unproven"]
            points = eq.get("unproven_points") \
                or (fast.get("stats") or {}).get("points_unproven_examples") or []
            return emit(verdict="REJECTED",
                        reason="equivalence not proven: "
                               f"{n} equivalence point{'s' if n != 1 else ''} left unproven",
                        equivalence=dict(proved=False, unproven=n, stage=eq["stage"]),
                        unproven_points=list(points[:12]),
                        equivalence_exit=eq["rc"],
                        **proof, metrics=s["cost"], elapsed_s=elapsed, **identity)

        cost = s["cost"]["cost"]
        ratio = max(0.7, 1.0 + (base - cost) / base)
        return emit(verdict="ACCEPTED", cost=cost, metrics=s["cost"],
                    base_cost=base, ratio=round(ratio, 6),
                    ratio_formula="max(0.7, 1 + (base - cost) / base)",
                    equivalence=dict(proved=True, unproven=0, stage=eq["stage"]),
                    **proof, elapsed_s=elapsed, **identity)


def module_name(design):
    """Module name = file name without `.v`, as the organiser's script assumes."""
    return os.path.basename(design).removesuffix(".v")


def read_base(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as base_file:
            m = re.search(r"^\s*cost\s*:\s*(\d+)", base_file.read(), re.M)
    except OSError:
        return None
    return (int(m.group(1)) or None) if m else None


if __name__ == "__main__":
    sys.exit(main())
