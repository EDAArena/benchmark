"""Run the ISPD 2009 Clock Network Synthesis evaluator with pinned ngspice."""
import math
import os
import re
import shlex
import shutil
import signal
import stat
import subprocess
import tempfile


ROOT = "/opt/eda-benchmark/evidence"
TOOLS = os.path.join(ROOT, "work/bench/ispd2009")
EVAL = os.path.join(TOOLS, "eval2009v10.pl")
MODELCARD = os.path.join(TOOLS, "tuned_45nm_HP.pm")

RESULT_TOKEN = re.compile(r"\S+", re.ASCII)
NODE_ID = re.compile(r"[A-Za-z0-9_]+")
COORDINATE = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")

# `ERROR` lines are the whole delivery channel for both rejections and fatal
# parse failures. `ERROR SUMMARY` does not exist in this evaluator.
ERROR_LINE = re.compile(r"^\s*ERROR\b")
SCORE_LINE = re.compile(
    r"^\s*(?P<case>\S+)\s+(?P<res>\S+)\s+CLR\s+(?P<clr>[-+0-9.eE]+)\s*\(ps\)\s+"
    r"C\s+(?P<cap>[-+0-9.eE]+)\s*\(s\s+(?P<scap>[-+0-9.eE]+)\s+b\s+"
    r"(?P<bcap>[-+0-9.eE]+)\s+w\s+(?P<wcap>[-+0-9.eE]+)\)\s*\(fF\)"
    r"(?:\s+maxNominalSkew\s+(?P<skew>[-+0-9.eE]+))?")

# The bare `die`s (`die if ...` without a message) print only this line.
BARE_DIE = re.compile(r"^\s*Died at (\S+) line (\d+)\.\s*$", re.M)
# `die if $label[0] ne "gin"`: the simulator run left no data table to read.
NO_WAVEFORM_LINE = 650
# The evaluator looks for this header row before it reads simulator data.
DATA_TABLE = re.compile(r"^Index\s", re.M)
# What the simulator prints when it refuses the deck: `Error on line N :`,
# `Error: ...`, or the front end's closing `Errors=N` with N > 0. A deck it
# accepted prints `Warning:` lines only.
SIMULATOR_ERROR = re.compile(r"^\s*Error\b|\bErrors=([1-9]\d*)")
CONTROL_WAVE_LIMIT = 256 * 1024 * 1024
# Node ids the pinned simulator does not read as a node name (measured). Only a
# hint for the detail; the verdict comes from the simulator's own report.
UNPARSABLE_NODE_ID = re.compile(r"[=(){}^&*/+'\"-]")


def _err(status, detail, objective=None):
    return dict(status=status, objective=objective, legal=None,
                spec_constraint_valid=None, detail=detail)


def case_files(case):
    d = case.get("input")
    if not d or not os.path.isdir(d):
        return None
    base = case.get("basename") or os.path.basename(os.path.normpath(d))
    return dict(dir=d, base=base,
                design=os.path.join(d, base),
                subckts=[os.path.join(d, "clkinv0.subckt"),
                         os.path.join(d, "clkinv1.subckt")])


# ------------------------------------------------------------------ the input

def read_input(design_path):
    """Parse enough of a benchmark to check a submission against it.

    Format (one record per line):
        <llx> <lly> <urx> <ury>
        source <name> <x> <y> <bufId>
        num sink N ; N x "id x y cap"
        num wirelib N ; N x "id unitR unitC"   (the ids are kept, for the control's wires)
        num buflib N ; N x "id subckt inverted inCap outCap outRes"
        simulation vdd <v1> <v2> ...      (several may appear)
        limit slew S
        limit cap C
        num blockage N ; N x "llx lly urx ury"
    """
    sinks, vdds, slew, cap, blockages, buflib = {}, [], None, None, [], {}
    wires = []
    src = None
    with open(design_path, encoding="utf-8", errors="replace") as fh:
        lines = fh.read().splitlines()
    i = 0
    while i < len(lines):
        ln = lines[i].strip()
        i += 1
        if not ln:
            continue
        w = ln.split()
        if w[0] == "source" and len(w) >= 5:
            src = dict(name=w[1], x=float(w[2]), y=float(w[3]), buf=w[4])
        elif w[0] == "num" and len(w) >= 2 and w[1] == "sink":
            for _ in range(int(w[2])):
                q = lines[i].split()
                i += 1
                sinks[q[0]] = (float(q[1]), float(q[2]))
        elif w[0] == "num" and len(w) >= 2 and w[1] == "wirelib":
            for _ in range(int(w[2])):
                wires.append(lines[i].split()[0])
                i += 1
        elif w[0] == "num" and len(w) >= 2 and w[1] == "buflib":
            n = int(w[2])
            for _ in range(n):
                q = lines[i].split()
                i += 1
                buflib[q[0]] = (q[1], q[2] == "1")
        elif w[0] == "simulation" and len(w) >= 3 and w[1] == "vdd":
            vdds.extend(float(x) for x in w[2:])
        elif w[0] == "limit" and len(w) >= 3:
            if w[1] == "slew":
                slew = float(w[2])
            elif w[1] == "cap":
                cap = float(w[2])
        elif w[0] == "num" and len(w) >= 2 and w[1] == "blockage":
            n = int(w[2])
            for _ in range(n):
                q = lines[i].split()
                i += 1
                blockages.append(tuple(float(x) for x in q[:4]))
    return dict(sinks=sinks, vdds=vdds, slew=slew, cap=cap,
                blockages=blockages, buflib=buflib, source=src, wirelib=wires)


def read_result(path):
    """Read the declared sections for the supplemental checks.

    Keep Perl's record boundaries and whitespace rules. The evaluator owns
    the syntax verdict, including the fields this reader does not use.
    """
    with open(path, encoding="latin-1", newline="\n") as fh:
        source = re.fullmatch(r"\s*sourcenode\s+(\S+)\s+(\S+)\s*", fh.readline(), re.ASCII)
        if not source:
            raise ValueError("first line is not sourcenode <id> <src>")
        line_number = 1

        def block(key):
            nonlocal line_number
            line_number += 1
            header = re.fullmatch(rf"\s*num\s+{key}\s+(\d+)\s*", fh.readline(), re.ASCII)
            if not header:
                raise ValueError(f"expected num {key} at line {line_number}")
            count = int(header.group(1))
            rows = []
            for _ in range(count):
                row = fh.readline()
                if not row:
                    raise ValueError(f"file ends in the {key} section")
                rows.append(RESULT_TOKEN.findall(row))
            line_number += count
            return rows

        return dict(src_id=source[1], src_name=source[2], nodes=block("node"),
                    sinknodes=block("sinknode"), wires=block("wire"), buffers=block("buffer"))


def _shown(node):
    """A node id as the solver wrote it, for a message. The file is read as Latin-1, as Perl reads it; the bytes of a
    UTF-8 letter are put back together for the reader, and what is not UTF-8 is replaced."""
    return node if node.isascii() else node.encode("latin-1").decode("utf-8", "replace")


def structure_problems(res):
    ids = [res["src_id"]]
    ids.extend(row[0] for row in res["nodes"] if row)
    ids.extend(row[0] for row in res["sinknodes"] if row)
    known = set(ids)
    undefined = sum(row[0] not in known or row[1] not in known
                    for block in ("wires", "buffers") for row in res[block] if len(row) == 3)
    problems = []
    if undefined:
        problems.append(f"{undefined} wire/buffer endpoints name undefined nodes")

    spellings = {}
    for node in ids:
        if not NODE_ID.fullmatch(node):
            problems.append(f"node id {_shown(node)[:80]!r} must use ASCII letters, digits or _")
            break
        lower = node.lower()
        # The script generates SEG_NODE_* for long wires and treats the other
        # two strings as markers in its zero-length merge.
        if lower.startswith("seg_node_") or node in {"__none__", "no_orig"}:
            problems.append(f"node id {_shown(node)[:80]!r} is reserved")
            break
        if spellings.setdefault(lower, node) != node:
            problems.append(f"node ids {_shown(spellings[lower])[:80]!r} and {_shown(node)[:80]!r} differ only by case")
            break

    for row in res["nodes"]:
        if len(row) == 3 and any(COORDINATE.fullmatch(field) is None or not math.isfinite(float(field))
                                 for field in row[1:]):
            problems.append(f"coordinates of node {_shown(row[0])[:80]!r} must be finite numbers")
            break

    sinks = [row[1] for row in res["sinknodes"] if len(row) == 2]
    if res["src_name"] in sinks:
        problems.append("a sinknode must name an input sink rather than the source id")
    if len(sinks) != len(set(sinks)):
        problems.append("each physical sink must appear in only one sinknode row")
    return problems


# ------------------------------------------------- an exit with no verdict

def simulator_reports(work, limit=65536):
    """Start of every `*.wave` file the evaluator left in `work`, by file name.

    The evaluator redirects each simulator run's standard output there and
    throws its standard error away, so these files are the only place the
    simulator's own words survive. The front end's report is at the top of the
    file; a data table for a large network starts within the same first bytes.
    """
    reports = {}
    for name in sorted(os.listdir(work)):
        if not name.endswith(".wave"):
            continue
        try:
            with open(os.path.join(work, name), encoding="utf-8", errors="replace") as fh:
                reports[name] = fh.read(limit)
        except OSError:
            reports[name] = ""
    return reports


def evaluator_exit_verdict(out_text, rc, waves, node_ids=()):
    """Verdict for an evaluator run that printed no `ERROR` line and no score line.

    Returns `None` when this is not the situation the function decides; the
    caller then keeps its generic JUDGE_ERROR.

    The official script stops with a bare `Died at <file> line 650.` when a
    simulator run left no data table for the clock input. That is the
    submission's doing when the simulator ran and refused the generated deck:
    its report then carries an error (`Error on line N`, `Error: ...`, or the
    front end's `Errors=N` with N > 0), as it does for a node id such as `a=b`
    or `n(1)`, which the script writes into the netlist as a node name. It is
    nobody's doing when the simulator produced nothing (not installed: an empty
    file) or accepted the deck but printed no table (non-convergence, a
    resource limit): those stay JUDGE_ERROR.

    `waves` maps file name -> start of the file, as `simulator_reports` returns.
    """
    die = BARE_DIE.search(out_text or "")
    if rc in (0, None) or die is None or int(die.group(2)) != NO_WAVEFORM_LINE:
        return None
    for name in sorted(waves or {}):
        lines = (waves[name] or "").splitlines()
        if any(DATA_TABLE.match(ln) for ln in lines):
            continue
        errors = []
        for k, ln in enumerate(lines):
            if not SIMULATOR_ERROR.search(ln):
                continue
            errors.append(ln.strip())
            if ln.rstrip().endswith(":") and k + 1 < len(lines):
                # `Error on line N :` is followed by the deck line itself.
                errors.append(lines[k + 1].strip())
        if not errors:
            continue
        culprits = sorted({str(i) for i in node_ids if i and UNPARSABLE_NODE_ID.search(str(i))})
        detail = {"kind": "simulation",
                  "evaluator": die.group(0).strip(),
                  "deck": name[:-len(".wave")] + ".spice",
                  "simulator_errors": errors[:6],
                  "note": "the simulator refused the netlist generated from the "
                          "result and produced no waveform; an illegal result, "
                          "not a judge failure"}
        if culprits:
            detail["node_ids_the_simulator_cannot_parse"] = culprits[:8]
        return dict(status="INVALID", objective=None, legal=False,
                    spec_constraint_valid=False, detail=detail)
    return None


# ------------------------------------------------------------------ the judge

def _evaluate(files, result_path, budget, ev, prefix="i09_", wave_limit=65536):
    """The evaluator on one result file: `(out_text, rc, waves)`, or `(None, None, {})` when it did not finish
    within `budget` seconds. `waves` maps each `*.wave` file it left to its first `wave_limit` bytes.
    `budget` is the organiser's limit on the evaluation, or None when the organiser stated none: the
    evaluator is then waited for as long as it runs.

    Run *without* -s/-b. Under those flags the evaluator prints violations and
    scores them; the contest's own run_eval2009.pl does that. Here a slew or
    blockage violation aborts instead, and the ERROR scan in `score` catches the
    capacitance rule, which never aborts.

    The evaluator resolves the `.subckt` files named in the benchmark as bare
    relative paths (`-r $subckt`, eval2009v10.pl:153), so it must run with its
    working directory holding them. A private temp dir keeps that requirement
    from turning into writes into the benchmark tree, and keeps two concurrent
    judge runs from racing over `*.spice` / `*.wave` scratch files.
    """
    work = tempfile.mkdtemp(prefix=prefix)
    waves = {}
    try:
        shutil.copy(files["design"], os.path.join(work, files["base"]))
        shutil.copy(result_path, os.path.join(work, "result.res"))
        shutil.copy(MODELCARD, os.path.join(work, os.path.basename(MODELCARD)))
        for s in files["subckts"]:
            shutil.copy(s, os.path.join(work, os.path.basename(s)))
        if ev.get("runtime") == "container":
            # Make the bind mount readable by the unprivileged judge uid. A
            # bind mount keeps the host's ownership, and a 0700 temp dir would
            # make the container see nothing.
            os.chmod(work, 0o755)
            for n in os.listdir(work):
                os.chmod(os.path.join(work, n), 0o644)
            out_text, rc = run_in_container(work, files["base"], timeout=budget,
                                            image=ev.get("image", None))
        else:
            out_text, rc = run(["perl", EVAL, files["base"], "result.res",
                                os.path.basename(MODELCARD)],
                               timeout=budget, cwd=work)
        # Before the scratch directory goes: the simulator's own reports, which
        # an exit without verdict is diagnosed from.
        waves = simulator_reports(work, limit=wave_limit)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return out_text, rc, waves


def _control_result(inp):
    """The least clock network the evaluator judges the way it judges any result, written from the design: one
    inverting buffer of the design beside the source, and every sink one wire away from its output.

    A sink reached from the source by wires alone has the source's inverted polarity, and the evaluator refuses
    it before any simulation (`ERROR sinknode ... is inverted`, line 337: measured) -- so the buffer is not
    optional. Its two nodes share a place outside every blockage, the design's own rule for a buffer; the wire
    code is the design's first. Whether the network is any good is the evaluator's to say (one buffer for every
    sink is refused on slew) -- a verdict is all the control needs.

    `None` when the design gives no wire code, no inverting buffer, no sink or no source to write it from, or
    no place beside the source for the buffer.
    """
    code = (inp.get("wirelib") or [None])[0]
    inverter = next((key for key, (_subckt, inverted) in inp["buflib"].items() if inverted), None)
    source = inp.get("source")
    if code is None or inverter is None or not inp["sinks"] or not source:
        return None
    place = next((x for x in range(int(source["x"]) + 1, int(source["x"]) + 1002)
                  if not any(llx <= x <= urx and lly <= source["y"] <= ury
                             for llx, lly, urx, ury in inp["blockages"])), None)
    if place is None:
        return None
    sinks = list(inp["sinks"])
    return ("sourcenode 0 " + source["name"] + "\nnum node 2\n"
            + "a %d %d\nb %d %d\n" % (place, int(source["y"]), place, int(source["y"]))
            + "num sinknode %d\n" % len(sinks)
            + "".join("s%d %s\n" % (k, sink) for k, sink in enumerate(sinks))
            + "num wire %d\n" % (len(sinks) + 1)
            + "0 a %s\n" % code
            + "".join("b s%d %s\n" % (k, code) for k in range(len(sinks)))
            + "num buffer 1\na b %s\n" % inverter)


def _control(files, inp, budget, ev):
    text = _control_result(inp)
    if text is None:
        return "no verdict", "could not be run: a clock network of one buffer could not be written for this design"
    with tempfile.TemporaryDirectory(prefix="i09ctl_") as folder:
        path = os.path.join(folder, "clock.res")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        # The data table is what is looked for here, past the simulator's warnings (`CONTROL_WAVE_LIMIT`).
        out_text, rc, waves = _evaluate(files, path, budget, ev, prefix="i09c_", wave_limit=CONTROL_WAVE_LIMIT)
    if out_text is None:
        return "timeout", f"did not finish within its {budget} s judge budget"
    errors = [ln.strip() for ln in out_text.splitlines() if ERROR_LINE.match(ln)]
    scored = [ln.strip() for ln in out_text.splitlines() if SCORE_LINE.match(ln)]
    if not errors and not scored:
        return "no verdict", (f"ended with exit status {rc} without a score: "
                              + out_text.strip()[-300:].replace("\n", " "))
    # The evaluator's words count only with a waveform behind them: a deck the simulator refused is its report,
    # not a verdict.
    if not any(DATA_TABLE.search(report) for report in waves.values()):
        return "no verdict", "gave no waveform: " + out_text.strip()[-300:].replace("\n", " ")
    return "verdict", errors[0] if errors else scored[-1]


def run(argv, timeout=None, cwd=None):
    """The command's output and exit status, or `(None, None)` when it did not finish within `timeout` seconds.

    `timeout` None (the organiser stated no limit on the evaluation) waits for the command as long as it runs; the
    3600 seconds this used to default to were the benchmark's own.
    """
    with subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          encoding="utf-8", errors="replace", cwd=cwd,
                          start_new_session=True) as process:
        try:
            stdout, stderr = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            # Perl starts ngspice through a shell. Stop both before a control
            # uses the same resources.
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.communicate()
            return None, None
        return stdout + stderr, process.returncode


def run_in_container(work, design_name, timeout=None, image=None):
    """Run the contest evaluator with the simulator in this judge image."""
    return run(["perl", EVAL, design_name, "result.res", os.path.basename(MODELCARD)],
               timeout=timeout, cwd=work)


def _invalid(detail):
    return dict(status="INVALID", objective=None, legal=False,
                spec_constraint_valid=False, detail=detail)


def _case_or_tool_error(errors):
    # The pinned Perl script opens the case and checks its libraries before
    # reading a result. A diagnostic from that code belongs to the judge.
    location = re.compile(rf" at {re.escape(EVAL)} line (\d+)\b")
    for diagnostic in errors:
        match = location.search(diagnostic)
        if match and (int(match[1]) in (65, 69) or 97 <= int(match[1]) < 190):
            return diagnostic
    return None


def score(case, output_dir, spec):
    f = case_files(case)
    if not f or not os.path.isfile(f["design"]):
        return _err("JUDGE_ERROR", f"case input missing: {f and f['design']}")
    for path in (EVAL, MODELCARD, *f["subckts"]):
        if not os.path.isfile(path) or not os.access(path, os.R_OK):
            return _err("JUDGE_ERROR", f"required case or evaluator file missing or unreadable: {path}")
    try:
        inp = read_input(f["design"])
    except (OSError, ValueError, IndexError) as error:
        return _err("JUDGE_ERROR", f"cannot read case input: {error}")

    entry = spec["run"]["entry_output"]
    out = os.path.join(output_dir, entry)
    try:
        mode = os.lstat(out).st_mode
    except FileNotFoundError:
        return _err("NO_OUTPUT", f"submission wrote no {entry}")
    except PermissionError as error:
        return _invalid(f"cannot read {entry}: {error.strerror or error}")
    except OSError as error:
        return _err("JUDGE_ERROR", f"cannot inspect {entry}: {error}")
    if not stat.S_ISREG(mode):
        shape = "is a directory" if stat.S_ISDIR(mode) else "is not a regular file"
        return _invalid(f"{entry} {shape}; the judge reads one regular file named {entry}")

    parse_note = None
    try:
        res = read_result(out)
    except (PermissionError, IsADirectoryError, FileNotFoundError) as error:
        return _invalid(f"cannot read {entry}: {error.strerror or error}")
    except ValueError as error:
        res, parse_note = None, str(error)

    if res is not None:
        problems = structure_problems(res)
        if problems:
            return _invalid(problems)

    jt = case.get("judge_time_s", spec.get("limits", {}).get("judge_time_s"))
    ev = spec.get("scoring", {}).get("evaluator", {})
    out_text, rc, waves = _evaluate(f, out, jt, ev)

    errors = [ln.strip() for ln in (out_text or "").splitlines() if ERROR_LINE.match(ln)]
    m = None
    for ln in (out_text or "").splitlines():
        mm = SCORE_LINE.match(ln)
        if mm:
            m = mm

    if out_text is None:
        failure = f"did not finish within its {jt} s judge budget"
        before = _err("JUDGE_TIMEOUT", "eval2009v10.pl exceeded its judge budget")
    elif errors:
        fault = _case_or_tool_error(errors)
        if fault:
            return _err("JUDGE_ERROR", fault)
        # Three flavours, all "no valid solution":
        #   `ERROR cap violation ...`        a hard constraint breached, score printed anyway
        #   `ERROR slew violation ...`        same, but only reachable with -s
        #   `ERROR: buffer ... overlaps blockage`  raises without -b
        #   `ERROR ... at <file> line N`      the evaluator refused to parse
        if any("violation" in e for e in errors):
            kind = "constraint"
        elif any("blockage" in e for e in errors):
            kind = "blockage"
        else:
            kind = "parse"
        detail = {"kind": kind, "errors": errors[:8], "n_errors": len(errors)}
        if parse_note:
            detail["format"] = parse_note
        return _invalid(detail)
    elif m is None:
        if rc not in (0, None):
            node_ids = ([res["src_id"]] + [r[0] for r in res["nodes"] + res["sinknodes"] if r]
                        if res is not None else ())
            refused = evaluator_exit_verdict(out_text, rc, waves, node_ids)
            if refused is not None:
                return refused
            before = _err("JUDGE_ERROR",
                          f"evaluator exited {rc} with no score: "
                          + out_text.strip()[-300:].replace("\n", " "))
        else:
            before = _err("JUDGE_ERROR",
                          "evaluator printed neither an ERROR nor a score: "
                          + out_text.strip()[-300:].replace("\n", " "))
        failure = (f"ended with exit status {rc} without a score: "
                   + out_text.strip()[-300:].replace("\n", " "))
    else:
        if res is None:
            return _invalid(f"cannot verify {entry}: {parse_note}")
        return _scored(m, res, inp)

    what, why = _control(f, inp, jt, ev)
    if what == "verdict":
        return dict(status="INVALID", objective=None, legal=False,
                    spec_constraint_valid=False,
                    detail={"kind": "evaluation", "stage": "evaluation",
                            "evaluator": failure, "exit": rc,
                            "control": "on a clock network of one buffer, built by the judge for this "
                                       "design, the evaluator answered: " + why,
                            "note": "the evaluator gave no verdict on the result and one on the judge's own "
                                    "network: an output the evaluator does not finish with, or stops on, "
                                    "fails its case"})
    # The evaluator fails there as well: the harness's, never charged -- `JUDGE_TIMEOUT` when the control did
    # not finish in its budget, `JUDGE_ERROR` otherwise -- with both failures in the detail.
    return _err("JUDGE_TIMEOUT" if what == "timeout" else "JUDGE_ERROR",
                before["detail"] + f"; the same evaluator on a clock network of one buffer for this design {why}")


def _scored(m, res, inp):
    """Extract the evaluator's metrics after it has accepted the result."""
    clr = float(m.group("clr"))
    cap = float(m.group("cap"))
    detail = {"cap_fF": cap,
              "sink_cap_fF": float(m.group("scap")),
              "buf_cap_fF": float(m.group("bcap")),
              "wire_cap_fF": float(m.group("wcap")),
              "vdds": inp["vdds"],
              "sinks": len(inp["sinks"]),
              "n_nodes": len(res["nodes"]),
              "n_buffers": len(res["buffers"]),
              "n_wires": len(res["wires"])}
    if m.group("skew"):
        detail["max_nominal_skew_ps"] = float(m.group("skew"))
    return dict(status="VALID", objective=clr, legal=True,
                spec_constraint_valid=True, detail=detail)
