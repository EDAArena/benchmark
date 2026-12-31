"""Scoring adapter for ISPD 2026 Post-Placement Buffering and Sizing.

This task is unlike the other seven in this benchmark in three ways, and each
one changes how the adapter has to work.

1. **Higher is better.** The objective is a *normalised improvement* over the
   pre-optimisation design, not a cost. A score of 0 means "no improvement over
   what the contest handed you"; negative means the design got worse.

2. **The judge is a tool flow, not a single binary.** Scoring means running
   OpenROAD's evaluation flow on the submitted DEF, then comparing its metrics
   against the same flow run on the unmodified input. The adapter therefore
   drives OpenROAD twice per case and computes the difference itself. It does
   not reimplement PPA -- every number comes from OpenSTA via OpenROAD.

3. **There are two hard gates and they use different script stacks.**
   Legality comes from `check_placement` inside the evaluation flow; logical
   equivalence comes from `netlist_equiv_check.py`, which needs node/net CSVs
   exported from both DEFs. A submission can be legal and not equivalent, or
   equivalent and not legal, and either one scores nothing. The two
   submitted files must also describe the same signal connectivity.

## The P0 defect this adapter exists to contain

`parse_log.py` reports `placement_legal` by looking for one of two strings:

    "Placement legalized."
    "Placement is legal; skip legalization."

`evaluation.tcl` prints neither. It prints the bare line

    "Placement is legal"

so the official parser emits an **empty** `placement_legal` field for every
submission scored through `evaluation.tcl`. Measured on the reference design:
the log contains `Placement is legal` at line 52 and the CSV column is blank.

Reading the CSV would therefore treat "unknown" as "fine". The adapter parses
the legality verdict from the log itself, and treats a missing verdict as a
failed evaluation and checks the original input to determine its cause.

    The reverse reading is also wrong: `evaluation_baseline.tcl` *does* print
    "Placement is legal; skip legalization.", so the parser works there -- and
    only there. That is why the defect does not show up in the contest's own
    baseline numbers.

## What is measured, and against what

Per the contest: all metrics except runtime use `pre_opt` (the input
`contest.def`) as the baseline. The adapter records the components the
statement defines, and returns `S_PPA` as the objective:

    S_PPA = 80*dTNS + 40*dDpower + 40*dLpower

The record includes raw ERC and overflow diagnostics. The full composite
requires unpublished overflow thresholds and the contest runtime and
displacement measurements.

## From-scratch boundary

The contest ranks only teams that implement their own method and excludes a
team that directly uses OpenROAD's resizer; its committee read the submitted
code. That is a rule about *how* a submission works, so no amount of output
inspection can verify it, and nothing here reads code. The judge therefore
reads the submission's own files itself: one whose code calls `repair_design`
or `repair_timing` is `INVALID`, and the verdict names the file and the line
(`resizer_calls`). A comment is not a call, and a Resizer that was modified
and renamed cannot be recognised; the adapter does not claim to prove it.
"""
import ast, csv, io, json, os, re, shutil, subprocess, tempfile, tokenize
from collections import Counter, defaultdict
from functools import partial
from math import isfinite
from pathlib import Path
from adapters.bns_connectivity import compare_topology, regular_file

# Relocatable: the judge runs this adapter from the host, the development
# loop runs it inside the task image. Both environments mount the benchmark
# tree at a different place, so the root is taken from the tree this file is
# installed in, with an override for the container layout.
# This file lives at `<evidence>/benchmark/adapters/`, so the evidence root is
# two levels up -- not one. Getting that wrong silently pointed every judge run
# at `<evidence>/benchmark/work/...`, which does not exist.
_HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = (os.environ.get("EDA_BENCH_EVIDENCE")
        or os.path.dirname(os.path.dirname(_HERE)))
BASE = os.environ.get("ISPD26_BASE") or os.path.join(ROOT, "work/bench/ispd2026")
TOOLS = os.path.join(BASE, "tools")
PLATFORM = os.path.join(BASE, "Platform/ASAP7")
OPENROAD = os.environ.get("OPENROAD", "/opt/openroad/openroad")
EQUIV = os.path.join(TOOLS, "equiv_check/netlist_equiv_check.py")
BLOCKAGE_CHECK = Path(__file__).with_name("bns_soft_blockages.tcl")

# Weights from the contest description §3.3.2.  These are not tuned here: they
# are the published values, recorded so a score can be recomputed.
W_TNS, W_DPOWER, W_LPOWER = 80.0, 40.0, 40.0

# `repair_design` / `repair_timing` are the baseline resizer. A submission that
# is nothing but a wrapper around them is excluded by the contest rules
# (contest description 3.3.2). `score` looks for the two names in the code of
# the frozen submission before it runs anything.
RESIZER_CALL = re.compile(r"\b(repair_design|repair_timing)\b")
RESIZER_REASON = ("The submission's own files call OpenROAD's Resizer commands repair_design or "
                  "repair_timing, which the task forbids")
CALLS_SHOWN = 20
# What is not read as code: the outputs of this task, documentation and logs.
UNREAD_SUFFIXES = (".def", ".v", ".sv", ".changelist", ".md", ".rst", ".txt", ".log")
UNREAD_NAMES = {"TASK.md"}
C_SUFFIXES = {".c", ".cc", ".cpp", ".cxx", ".h", ".hpp", ".hh"}
READ_LIMIT = 16 * 1024 * 1024


def without_comments(text, c_style=False):
    """Tcl, a shell or C with its comments blanked; positions are kept. `#`
    starts a comment outside quotes unless it follows `$` or a word character
    (`$#`, `${#a}`); in C `//` and `/* */` are comments as well."""
    out, i, quote = [], 0, None
    while i < len(text):
        ch = text[i]
        if quote:
            if ch == "\\" and quote != "{" and i + 1 < len(text):
                out.append(text[i:i + 2])
                i += 2
                continue
            if ch == quote:
                quote = None
            out.append(ch)
        elif ch in "\"'{" and not (c_style and ch == "{"):
            quote, out = ("}" if ch == "{" else ch), out + [ch]
        elif ch == "#" and not (i and text[i - 1] in "$" or text[i - 1].isalnum() or text[i - 1] == "_"):
            end = text.find("\n", i)
            end = len(text) if end < 0 else end
            out.append(" " * (end - i))
            i = end
            continue
        elif c_style and text.startswith("//", i):
            end = text.find("\n", i)
            end = len(text) if end < 0 else end
            out.append(" " * (end - i))
            i = end
            continue
        elif c_style and text.startswith("/*", i):
            end = text.find("*/", i + 2)
            end = len(text) if end < 0 else end + 2
            out.append("".join(c if c == "\n" else " " for c in text[i:end]))
            i = end
            continue
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def python_text(text):
    """Python with its comments and docstrings blanked; None when it does not parse."""
    try:
        tree = ast.parse(text)
        comments = [token for token in tokenize.generate_tokens(io.StringIO(text).readline)
                    if token.type == tokenize.COMMENT]
    except (SyntaxError, ValueError, tokenize.TokenError):
        return None
    blanks = [(token.start, token.end) for token in comments]
    for node in ast.walk(tree):
        if (isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body
                and isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant)):
            value = node.body[0].value
            blanks.append(((value.lineno, value.col_offset), (value.end_lineno, value.end_col_offset)))
    lines = text.splitlines(keepends=True)
    for (first, column), (last, end) in blanks:
        for number in range(first, last + 1):
            line = lines[number - 1]
            a, b = (column if number == first else 0), (end if number == last else len(line.rstrip("\r\n")))
            lines[number - 1] = line[:a] + " " * (b - a) + line[b:]
    return "".join(lines)


def resizer_calls(submission):
    """Where the files of a frozen submission call the Resizer's repair
    commands: [{file, line, text}]. Comments and docstrings are not calls, and
    symlinks, binaries, large files, outputs, documentation and logs are not read."""
    found = []
    root = Path(submission)
    for path in sorted(root.rglob("*")) if root.is_dir() else []:
        if (path.is_symlink() or not path.is_file() or path.suffix.lower() in UNREAD_SUFFIXES
                or path.name in UNREAD_NAMES):
            continue
        try:
            with path.open("rb") as source:
                data = source.read(READ_LIMIT + 1)
        except OSError:
            # Not readable here. Development feedback reads the submission where the model
            # left it, as another user; the sealed judge reads the host's copy of it, and
            # a file its owner cannot read is of no use to the solver either.
            continue
        if len(data) > READ_LIMIT or b"\0" in data[:8192]:
            continue
        text = data.decode("utf-8", errors="replace")
        code = python_text(text) if path.suffix == ".py" else None
        if code is None:
            code = without_comments(text, path.suffix.lower() in C_SUFFIXES)
        lines = text.split("\n")
        for number, line in enumerate(code.split("\n"), 1):
            if RESIZER_CALL.search(line):
                found.append(dict(file=path.relative_to(root).as_posix(), line=number,
                                  text=lines[number - 1].strip()[:160]))
    return found


def _err(status, detail, objective=None):
    return dict(status=status, objective=objective, legal=None,
                spec_constraint_valid=None, detail=detail)


class EvaluationFailure(RuntimeError):
    """A native stage ended without a usable verdict or result."""


_STAGE_FAILURES = (EvaluationFailure, subprocess.TimeoutExpired, OSError, UnicodeError, csv.Error)


def _failure_message(error):
    if isinstance(error, subprocess.TimeoutExpired):
        logs = [text.decode(errors="replace") if isinstance(text, bytes) else text
                for text in (error.stdout, error.stderr) if text]
        return " ".join([str(error), *logs])[-420:]
    return str(error)[-420:]


def _invalid(stage, reason):
    return dict(status="INVALID", objective=None, legal=None, spec_constraint_valid=False,
                detail={"kind": stage, "reason": reason})


def _control(run):
    """The same stage on a trusted input of the case's own: `(gave, did_not_finish, words)`."""
    try:
        run()
    except _STAGE_FAILURES as failure:
        return False, isinstance(failure, subprocess.TimeoutExpired), _failure_message(failure)
    return True, False, ""


def _judge_step(stage, evaluate, *, control=None):
    """When there is no native result, check the same stage on trusted inputs."""
    try:
        return evaluate(), None
    except _STAGE_FAILURES as failure:
        reason = _failure_message(failure)
        status = "JUDGE_TIMEOUT" if isinstance(failure, subprocess.TimeoutExpired) else "JUDGE_ERROR"
        if control is not None:
            gave, did_not_finish, words = _control(control)
            if gave:
                return None, _invalid(stage, reason)
            reason += f" | control: {words}"
            status = "JUDGE_TIMEOUT" if did_not_finish else "JUDGE_ERROR"
        return None, _err(status, f"{stage}: {reason}")


# ------------------------------------------------------------- floorplan and power grid

def _layout_records(report, via_geometries):
    records = defaultdict(Counter)
    via_ids = {}
    for line in report:
        kind, _, value = line.partition(" ")
        if kind == "G":
            number, _, geometry = value.partition(" ")
            via_ids[number] = via_geometries.setdefault(geometry, len(via_geometries))
        elif kind == "X":
            route, _, number = value.rpartition(" ")
            records["X"][f"{route} {via_ids[number]}"] += 1
        elif kind in {"D", "R", "T", "S", "W", "I"}:
            records[kind][value] += 1
    return records


def _wire_coverage(wires):
    """Merge collinear OpenDB boxes with the same net, layer and routing attributes."""
    intervals = defaultdict(list)
    other = Counter()
    for record, count in wires.items():
        attributes, direction, xlo, ylo, xhi, yhi = record.rsplit(" ", 5)
        # OpenDB's dbSBox directions for horizontal and vertical paths.
        if direction == "1":
            intervals[attributes, direction, ylo, yhi].append((int(xlo), int(xhi)))
        elif direction == "2":
            intervals[attributes, direction, xlo, xhi].append((int(ylo), int(yhi)))
        else:
            other[record] = count

    coverage = {}
    for key, spans in intervals.items():
        merged = []
        for start, end in sorted(spans):
            if merged and start <= merged[-1][1]:
                previous_start, previous_end = merged[-1]
                merged[-1] = (previous_start, max(previous_end, end))
            else:
                merged.append((start, end))
        coverage[key] = merged
    return coverage, other


def floorplan_problem(seed_report, output_report):
    """Compare the floorplan and power grid that OpenDB read in both DEFs."""
    # A via array can contain thousands of rectangles. Compare each definition
    # once, then compare its placements using an ID shared by the two reports.
    via_geometries = {}
    seed = _layout_records(seed_report, via_geometries)
    output = _layout_records(output_report, via_geometries)
    if seed["D"] != output["D"]:
        return "DIEAREA or UNITS differ from the input"
    if seed["R"] != output["R"]:
        changed = (seed["R"] - output["R"]) or (output["R"] - seed["R"])
        row = bytes.fromhex(next(iter(changed)).split()[0]).decode()
        return f"ROW {row} differs from the input"
    if seed["T"] != output["T"]:
        return "TRACKS differ from the input"
    if seed["S"] != output["S"] or seed["X"] != output["X"]:
        return "the power grid (SPECIALNETS) differs from the input"
    if seed["W"] != output["W"] and _wire_coverage(seed["W"]) != _wire_coverage(output["W"]):
        return "the power grid (SPECIALNETS) differs from the input"
    # Newly inserted buffers/inverters may connect to the existing grid.
    if seed["I"] - output["I"]:
        return "the input's cell connections to the power grid (SPECIALNETS) must be preserved"
    return None


# ----------------------------------------------------------------- log parsing

def parse_metrics(log_text, workdir):
    """Numbers from the contest's own parser; legality from the log itself.

    `parse_log.py` handles the unit banners and the power table, so the PPA
    and ERC diagnostics come from it. Read placement legality from the
    evaluation verdict because the parser does not recognize its banner.
    """
    out = {}
    # A unique pair per call. Reusing one filename inside the same scratch
    # directory made the second parse read the first run's CSV, which silently
    # turned the baseline into the submission and zeroed every delta.
    fd, lp = tempfile.mkstemp(prefix="_m", suffix=".log", dir=workdir)
    os.close(fd)
    cp = lp[:-4] + ".csv"
    with open(lp, "w", encoding="utf-8") as f:
        f.write(log_text)
    # No limit of the parser's own: the organiser limits the flow (five hours) and states none for the steps after it.
    p = subprocess.run(["python3", "-I", os.path.join(TOOLS, "parse_log.py"),
                        lp, "--csv", cp],
                       capture_output=True, text=True, timeout=None)
    if p.returncode or not os.path.isfile(cp):
        raise EvaluationFailure(f"parse_log.py exit {p.returncode}: {(p.stdout + p.stderr)[-300:]}")
    with open(cp, newline="", encoding="utf-8") as f:
        row = next(csv.DictReader(f), None)
    if row is None:
        raise EvaluationFailure("parse_log.py produced no metric row")
    for k, v in row.items():
        if v in (None, ""):
            continue
        try:
            out[k] = float(v)
        except ValueError:
            out[k] = v
    # Legality, from the two line forms the two scripts actually print.
    if re.search(r"^\s*Placement is legal\s*$", log_text, re.M) or \
       re.search(r"Placement is legal; skip legalization\.", log_text):
        out["placement_legal"] = 1
    elif re.search(r"Placement is NOT legal|check_placement reported errors", log_text):
        out["placement_legal"] = 0
    # else: absent. The caller must treat that as unknown, not as fine.
    return out


# ------------------------------------------------------------------ the flow

class SubmittedDefRejected(EvaluationFailure):
    """OpenDB explicitly refused the DEF."""


def _read_blockages(design_name, folder, source, report, timeout, *, fixed_only):
    env = dict(os.environ, TOP_PROJ_DIR=BASE, DESIGN_NAME=design_name, FOLDER_NAME=folder,
               EDA_BLOCKAGE_DEF=str(source), EDA_BLOCKAGE_OUTPUT=str(report),
               EDA_BLOCKAGE_CONTROL=str(int(fixed_only)))
    proc = subprocess.run([OPENROAD, "-exit", str(BLOCKAGE_CHECK)], env=env,
                          capture_output=True, text=True, timeout=timeout)
    if proc.returncode or "EDA_BLOCKAGE_CHECK_COMPLETE" not in proc.stdout or not report.is_file():
        log = proc.stdout + proc.stderr
        if "EDA_BLOCKAGE_DEF_REJECTED" in log:
            raise SubmittedDefRejected(log[-400:])
        raise EvaluationFailure(f"exit {proc.returncode}: {log[-400:]}")
    return report.read_text().splitlines()


def check_blockages(design_dir, design_name, folder, output, scratch, timeout):
    """Check contestant geometry against the original fixed blockage regions."""
    seed = Path(design_dir) / "contest.def"
    original, failure = _judge_step(
        "original placement blockages",
        partial(_read_blockages, design_name, folder, seed, Path(scratch) / "original.placement",
                timeout, fixed_only=True))
    if failure:
        return failure

    def submitted_blockages():
        try:
            return _read_blockages(design_name, folder, output, Path(scratch) / "submission.placement",
                                   timeout, fixed_only=False)
        except SubmittedDefRejected as error:
            return error

    submission, failure = _judge_step(
        "submitted placement blockages", submitted_blockages,
        control=partial(_read_blockages, design_name, folder, seed, Path(scratch) / "control.placement",
                        timeout, fixed_only=False))
    if failure:
        return failure
    if isinstance(submission, SubmittedDefRejected):
        return dict(status="INVALID", objective=None, legal=False, spec_constraint_valid=False,
                    detail={"kind": "def_unparsable", "log_tail": str(submission)})

    problem = floorplan_problem(original, submission)
    if problem:
        return _invalid("floorplan", problem)

    if sorted(row for row in submission if row.startswith("B ")) != sorted(
            row for row in original if row.startswith("B ")):
        return dict(status="INVALID", objective=None, legal=False, spec_constraint_valid=False,
                    detail={"kind": "changed_placement_blockages"})
    original_fixed = {row for row in original if row.startswith("F ")}
    violations = [row.split()[1] for row in submission
                  if row.startswith("V ") or row.startswith("F ") and row not in original_fixed]
    if violations:
        return dict(status="INVALID", objective=None, legal=False, spec_constraint_valid=False,
                    detail={"kind": "soft_blockage_overlap", "count": len(violations),
                            "instances": [bytes.fromhex(name).decode() for name in violations[:10]]})
    return None


def _point_to_case(setup, **paths):
    text = setup.read_text(encoding="utf-8")
    for variable, path in paths.items():
        text, count = re.subn(rf"(?m)^[ \t]*set[ \t]+{variable}[ \t]+[^\r\n]*$",
                              lambda _: f"set {variable} {{{path}}}", text)
        if count != 1:
            raise EvaluationFailure(f"expected one {variable} assignment in design_setup.tcl, found {count}")
    setup.write_text(text, encoding="utf-8")


def run_flow(design_dir, script_dir, folder, design_name, netlist_dir, out_dir, timeout):
    """Run `evaluation.tcl` on one DEF, in its own scratch tree.

    OpenROAD opens `lib_setup.tcl` and `design_setup.tcl` from the working
    directory, so each run needs its own copy of the design's *script*
    directory -- which is `scripts/<design>/`, not the benchmark data
    directory -- with `design_setup.tcl` repointed at the DEF under test.
    """
    d = tempfile.mkdtemp(prefix="i26_", dir=out_dir)
    sdir = os.path.join(d, "scripts")
    shutil.copytree(script_dir, sdir)
    tcl = os.path.join(sdir, "design_setup.tcl")
    _point_to_case(Path(tcl), def_file=Path(netlist_dir) / "contest.def",
                   verilog_netlist=Path(netlist_dir) / "contest.v",
                   sdc_file=Path(design_dir) / "contest.sdc")

    env = dict(os.environ,
               TOP_PROJ_DIR=BASE, PROJ_DIR=TOOLS,
               DESIGN_NAME=design_name, FOLDER_NAME=folder,
               CONGESTION_REPORT=os.path.join(d, "congestion.rpt"))
    p = subprocess.run([OPENROAD, "-exit", os.path.join(TOOLS, "evaluation.tcl")],
                       cwd=sdir, capture_output=True, text=True,
                       timeout=timeout, env=env)
    return (p.stdout or "") + (p.stderr or ""), p.returncode


def export_csvs(design_dir, script_dir, design_name, folder, netlist_dir, out_dir, timeout):
    """DEF -> node.csv / nets.csv, for the equivalence checker."""
    d = tempfile.mkdtemp(prefix="i26eq_", dir=out_dir)
    sdir = os.path.join(d, "scripts")
    shutil.copytree(script_dir, sdir)
    tcl = os.path.join(sdir, "design_setup.tcl")
    _point_to_case(Path(tcl), def_file=Path(netlist_dir) / "contest.def",
                   sdc_file=Path(design_dir) / "contest.sdc")
    # `run_equiv_check.tcl` hardcodes `./${folder}/node.csv` relative to the
    # working directory, so that directory has to exist before it runs.
    os.makedirs(os.path.join(sdir, folder), exist_ok=True)
    env = dict(os.environ, TOP_PROJ_DIR=BASE, PROJ_DIR=TOOLS,
               DESIGN_NAME=design_name, FOLDER_NAME=folder,
               POST_NODE=os.path.join(sdir, folder, "node.csv"),
               POST_NET=os.path.join(sdir, folder, "nets.csv"))
    p = subprocess.run([OPENROAD, "-exit", os.path.join(TOOLS, "run_equiv_check.tcl")],
                       cwd=sdir, capture_output=True, text=True,
                       timeout=timeout, env=env)
    # The script writes to `./<folder>/`, not to the paths in POST_NODE/POST_NET
    # -- it ignores the environment. The checker expects a directory holding
    # `node.csv` and `nets.csv`, so return that directory.
    produced = os.path.join(sdir, folder)
    if not (os.path.exists(os.path.join(produced, "node.csv"))
            and os.path.exists(os.path.join(produced, "nets.csv"))):
        return None, (p.stdout or "") + (p.stderr or ""), p.returncode or 1
    return produced, (p.stdout or "") + (p.stderr or ""), p.returncode


def check_equivalence(pre_dir, post_dir, timeout):
    """Official checker. `pre_opt` and `post_opt` are directories holding
    node.csv and nets.csv."""
    p = subprocess.run(["python3", "-I", EQUIV,
                        "--pre_opt", pre_dir, "--post_opt", post_dir,
                        "--equiv_cells", os.path.join(TOOLS,
                                                      "equiv_check/asap7_equivalent_cell_list.csv")],
                       capture_output=True, text=True, timeout=timeout,
                       cwd=os.path.join(TOOLS, "equiv_check"))
    out = (p.stdout or "") + (p.stderr or "")
    results = [line.strip() for line in p.stdout.splitlines() if line.strip().startswith("RESULT:")]
    if p.returncode == 0 and results == ["RESULT: EQUIVALENT"]:
        return True, out
    if p.returncode == 1 and results == ["RESULT: NOT EQUIV"]:
        return False, out
    raise EvaluationFailure(f"netlist_equiv_check.py exit {p.returncode}: {out.strip()[-350:]}")


# ---------------------------------------------------------------------- entry

def score(case, output_dir, spec):
    submission = spec.get("submission_dir")
    if not submission or not os.path.isdir(submission):
        return _err("JUDGE_ERROR", "the judge was not given the submission's directory, so the rule on the "
                                   "Resizer's repair commands cannot be decided")
    calls = resizer_calls(submission)
    if calls:
        return dict(status="INVALID", objective=None, legal=None, spec_constraint_valid=False,
                    detail=dict(reason=RESIZER_REASON, calls=calls[:CALLS_SHOWN], count=len(calls)))
    design_name = case.get("design_name") or case["id"]
    folder = case.get("folder") or ""
    # The original design is the input the case declares: the directory the solver was given.
    # The contest's scripts reach the inputs through the three variables of `design_setup.tcl`,
    # which `run_flow` and `export_csvs` set, so nothing here needs the layout
    # `${top_proj_dir}/Benchmarks/<design>/<folder>`. Guessing the directory from the names read
    # a copy in the sealed judge and no directory at all in the development judge for the three
    # public cases whose input is the solver-input tree, where `./devscore` answered JUDGE_ERROR.
    design_dir = case.get("input") or ""
    script_dir = os.path.join(TOOLS, "designs", design_name)
    if not os.path.isdir(design_dir):
        return _err("JUDGE_ERROR", f"case directory missing: {design_dir}")
    if not os.path.isdir(script_dir):
        return _err("JUDGE_ERROR", f"script directory missing: {script_dir}")
    for filename in ("contest.def", "contest.v", "contest.sdc"):
        source = os.path.join(design_dir, filename)
        if not os.path.isfile(source) or not os.access(source, os.R_OK):
            return _err("JUDGE_ERROR", f"case input missing or unreadable: {filename}")

    out = os.path.join(output_dir, spec["run"]["entry_output"])
    sub_v = os.path.join(output_dir, case.get("entry_verilog") or "contest.v")
    try:
        os.lstat(out)
    except FileNotFoundError:
        return _err("NO_OUTPUT", f"submission wrote no {spec['run']['entry_output']}")
    except PermissionError as error:
        return _invalid("output", f"{spec['run']['entry_output']} could not be read: {error.strerror or error}")
    except OSError as error:
        return _err("JUDGE_ERROR", f"cannot inspect {spec['run']['entry_output']}: {error}")

    timeout = spec.get("limits", {}).get("judge_time_s", 3600)
    with tempfile.TemporaryDirectory(prefix="i26score_") as scratch:
        subdir = os.path.join(scratch, "sub")
        os.mkdir(subdir)
        for filename, path in (("contest.def", out), ("contest.v", sub_v)):
            try:
                if not regular_file(path):
                    return _invalid("output", f"{filename} must be a regular file")
                if not os.path.getsize(path):
                    return _invalid("output", f"{filename} is empty")
                with open(path, "rb") as submitted:
                    with open(os.path.join(subdir, filename), "wb") as copy:
                        shutil.copyfileobj(submitted, copy)
            except FileNotFoundError as error:
                if error.filename != path:
                    raise
                return _invalid("output", f"submission wrote no {filename}")
            except PermissionError as error:
                if error.filename != path:
                    raise
                return _invalid("output", f"{filename} could not be read: {error.strerror}")

        out, sub_v = (os.path.join(subdir, filename) for filename in ("contest.def", "contest.v"))
        blockage, failure = _judge_step(
            "placement blockages",
            partial(check_blockages, design_dir, design_name, folder, out, scratch, timeout))
        if failure or blockage:
            return failure or blockage

        def read_topology(definition, verilog):
            status, detail = compare_topology(BASE, design_name, definition, verilog, scratch, spec["limits"])
            if status and status != "INVALID":
                raise EvaluationFailure(str(detail))
            return detail

        def topology_control():
            detail = read_topology(*(os.path.join(design_dir, file) for file in ("contest.def", "contest.v")))
            # A mismatch is a verdict only after both files were parsed.
            if detail and detail["kind"] != "def_verilog_disagree":
                raise EvaluationFailure(str(detail))

        disagreement, failure = _judge_step(
            "DEF/Verilog topology", partial(read_topology, out, sub_v), control=topology_control)
        if failure:
            return failure
        if disagreement:
            return dict(status="INVALID", objective=None, legal=None, spec_constraint_valid=False,
                        detail=disagreement)

        def flow_metrics(netlist_dir):
            log, rc = run_flow(design_dir, script_dir, folder, design_name, netlist_dir, scratch, timeout)
            metrics = parse_metrics(log, scratch)
            if metrics.get("placement_legal") == 0:
                return metrics, log
            if rc or metrics.get("placement_legal") != 1:
                raise EvaluationFailure(f"evaluation.tcl exit {rc}: {log.strip()[-350:]}")
            for key in ("tns", "total_power", "leakage_power"):
                value = metrics.get(key)
                if not isinstance(value, (int, float)) or not isfinite(value):
                    raise EvaluationFailure(f"evaluation produced no finite {key}")
            return metrics, log

        def baseline():
            metrics, log = flow_metrics(design_dir)
            if metrics["placement_legal"] != 1:
                raise EvaluationFailure(f"the original placement failed: {log.strip()[-350:]}")
            return metrics

        m_and_log, failure = _judge_step("evaluation", partial(flow_metrics, subdir), control=baseline)
        if failure:
            return failure
        m, log = m_and_log
        if m["placement_legal"] == 0:
            return dict(status="INVALID", objective=None, legal=False, spec_constraint_valid=False,
                        detail={"kind": "illegal_placement", "note": "check_placement rejected the DEF",
                                "log_tail": log.strip()[-400:]})

        def export(netlist_dir):
            csv_dir, log, rc = export_csvs(design_dir, script_dir, design_name, folder,
                                          netlist_dir, scratch, timeout)
            if rc or csv_dir is None:
                raise EvaluationFailure(f"run_equiv_check.tcl exit {rc}: {log.strip()[-350:]}")
            return csv_dir

        if all(os.path.isfile(os.path.join(design_dir, name)) for name in ("node.csv", "nets.csv")):
            pre_csv = design_dir
        else:
            pre_csv, failure = _judge_step("input DEF CSV export", partial(export, design_dir))
            if failure:
                return failure
        sub_csv, failure = _judge_step("submitted DEF CSV export", partial(export, subdir),
                                       control=partial(export, design_dir))
        if failure:
            return failure

        def equivalence_control():
            ok, log = check_equivalence(pre_csv, pre_csv, timeout)
            if not ok:
                raise EvaluationFailure(f"the input failed equivalence with itself: {log.strip()[-320:]}")

        equivalence, failure = _judge_step("netlist equivalence",
                                          partial(check_equivalence, pre_csv, sub_csv, timeout),
                                          control=equivalence_control)
        if failure:
            return failure
        eq_ok, eq_log = equivalence
        if not eq_ok:
            return dict(status="INVALID", objective=None, legal=True, spec_constraint_valid=False,
                        detail={"kind": "not_equivalent", "note": "netlist_equiv_check.py rejected the submission",
                                "tail": eq_log.strip()[-400:]})

        b, failure = _judge_step("baseline evaluation", baseline)
        if failure:
            return failure
        d_tns = (m["tns"] - b["tns"]) / abs(b["tns"] + 1e-12)
        base_dynamic = b["total_power"] - b["leakage_power"]
        sub_dynamic = m["total_power"] - m["leakage_power"]
        d_dp = (base_dynamic - sub_dynamic) / abs(base_dynamic + 1e-12) if b["total_power"] else 0.0
        d_lp = (b["leakage_power"] - m["leakage_power"]) / abs(b["leakage_power"] + 1e-12) \
            if b["leakage_power"] else 0.0
        s_ppa = W_TNS * d_tns + W_DPOWER * d_dp + W_LPOWER * d_lp

        detail = dict(
            s_ppa=s_ppa, d_tns=d_tns, d_dpower=d_dp, d_lpower=d_lp,
            sub=dict(tns=m.get("tns"), wns=m.get("wns"),
                     total_power=m.get("total_power"),
                     leakage_power=m.get("leakage_power"),
                     slew_over_sum=m.get("slew_over_sum"),
                     cap_over_count=m.get("cap_over_count"),
                     cap_over_sum=m.get("cap_over_sum"),
                     fanout_over_sum=m.get("fanout_over_sum"),
                     max_gr_overflow=m.get("max_gr_overflow"),
                     total_gr_overflow=m.get("total_gr_overflow"),
                     total_insts=m.get("total_insts")),
            base=dict(tns=b.get("tns"), wns=b.get("wns"),
                      total_power=b.get("total_power"),
                      leakage_power=b.get("leakage_power"),
                      total_insts=b.get("total_insts")),
            weights=dict(tns=W_TNS, dpower=W_DPOWER, lpower=W_LPOWER),
            note="objective is the documented S_PPA component. The record "
                 "includes measured ERC and overflow. The original composite "
                 "also uses runtime baselines and displacement.")
        return dict(status="VALID", objective=round(s_ppa, 6), legal=True,
                    spec_constraint_valid=True, detail=detail)
