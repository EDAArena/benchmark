"""Run the ISPD 2010 High-Performance Clock Network Synthesis evaluator with ngspice.

Official evaluation combines:
  1. `eval2010v07.pl -f -v 1 <design> result.res tuned_45nm_HP.pm` (without `-s` or `-b`),
     with deterministic Perl seed `srand(1)` (`-f`) and per-simulation reporting (`-v 1`),
     patched on line 449 (`@totCap = (0) x scalar(@nodeIdArr);`) so internal nodes with
     only buffer connections and zero incident wires emit `0f` rather than bare `f` in SPICE.
  2. `getFinalStatv1.pl`'s 95th-percentile local clock skew criterion (ISPD 2010 contest
     results slides 27-36): across the N (`num simulation`) sorted per-simulation `wLCS`
     measurements `s[0] <= ... <= s[N-1]`,
         idx = int((N - 1) * 95 / 100)
         wlcs_p95 = (s[idx] + s[idx + 1]) / 2.0
     must satisfy `wlcs_p95 <= limit localskew`, while every simulation must satisfy the
     10%-90% slew limit (`<= limit slew`) with valid 10%/50%/90% crossings at all sinks
     and buffer inputs. Note that `eval2010v07.pl` line 800 prints
     `ERROR wLCS violation <globalMax> > <limit>` against the 100th-percentile maximum;
     as documented on slides 27-36 (where winning solutions have `max > limit` while
     `95th <= limit`), legality is governed by `wlcs_p95 <= limit`, whereas every other
     `ERROR` line (slew, missing threshold crossing, blockage, connectivity, polarity,
     coverage, syntax) is an immediate rejection (`INVALID`).
  3. Primary objective: total clock capacitance `cap_fF` (minimize), tie-broken
     lexicographically by `wlcs_p95_ps` and then `solver_cpu_s`.
"""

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
TOOLS = os.path.join(ROOT, "work/bench/ispd2010")
EVAL = os.path.join(TOOLS, "eval2010v07.pl")
MODELCARD = os.path.join(TOOLS, "tuned_45nm_HP.pm")

RESULT_TOKEN = re.compile(r"\S+", re.ASCII)
NODE_ID = re.compile(r"[A-Za-z0-9_]+")
COORDINATE = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")

ERROR_LINE = re.compile(r"^\s*ERROR\b")
WLCS_MAX_ERROR = re.compile(r"^\s*ERROR\s+wLCS\s+violation\b")
SIM_LINE = re.compile(
    r"^\s*nominal\s+skew\s+(?P<nskew>[-+0-9.eE]+)\s*\(ps\)\s+"
    r"wLCS\s+(?P<wlcs>[-+0-9.eE]+)\s*\(ps\)\s*$"
)
SCORE_LINE = re.compile(
    r"^\s*(?P<case>\S+)\s+(?P<res>\S+)\s+wLCS\s+(?P<wlcs_max>[-+0-9.eE]+)\s*\(ps\)\s+"
    r"C\s+(?P<cap>[-+0-9.eE]+)\s*\(s\s+(?P<scap>[-+0-9.eE]+)\s+b\s+"
    r"(?P<bcap>[-+0-9.eE]+)\s+w\s+(?P<wcap>[-+0-9.eE]+)\)\s*\(fF\)"
    r"(?:\s+maxNominalSkew\s+(?P<skew>[-+0-9.eE]+))?"
)

BARE_DIE = re.compile(r"^\s*Died at (\S+) line (\d+)\.\s*$", re.M)
NO_WAVEFORM_LINES = {683, 724}
DATA_TABLE = re.compile(r"^Index\s", re.M)
SIMULATOR_ERROR = re.compile(r"^\s*Error\b|\bErrors=([1-9]\d*)")
CONTROL_WAVE_LIMIT = 64 * 1024 * 1024
UNPARSABLE_NODE_ID = re.compile(r"[=(){}^&*/+'\"-]")

_NGSPICE_CACHE = {}


def _err(status, detail, objective=None):
    return dict(
        status=status,
        objective=objective,
        legal=None,
        spec_constraint_valid=None,
        detail=detail,
    )


def _invalid(detail):
    return dict(
        status="INVALID",
        objective=None,
        legal=False,
        spec_constraint_valid=False,
        detail=detail,
    )


def _resolve_case_dir(raw_dir):
    if not raw_dir:
        return None
    if os.path.isdir(raw_dir):
        return raw_dir
    if not os.path.isabs(raw_dir):
        cand = os.path.join(ROOT, raw_dir)
        if os.path.isdir(cand):
            return cand
    return None


def case_files(case):
    d = _resolve_case_dir(case.get("input"))
    if not d:
        return None
    base = case.get("basename") or os.path.basename(os.path.normpath(d))
    return dict(
        dir=d,
        base=base,
        design=os.path.join(d, base),
        subckts=[
            os.path.join(d, "clkinv0.subckt"),
            os.path.join(d, "clkinv1.subckt"),
        ],
    )


def _probe_cmd(argv, extra_env=None):
    env = os.environ.copy()
    if extra_env:
        env.update(extra_env)
    try:
        res = subprocess.run(
            argv,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=env,
            timeout=10,
            check=False,
        )
        return res.returncode == 0
    except OSError:
        return False


def _resolve_ngspice():
    """Locate a working ngspice invocation: (argv_prefix, extra_env) or None."""
    cache_key = (
        os.environ.get("NGSPICE_BINARY", ""),
        os.environ.get("PATH", ""),
        os.environ.get("LD_LIBRARY_PATH", ""),
    )
    if cache_key in _NGSPICE_CACHE:
        return _NGSPICE_CACHE[cache_key]

    candidates = []
    env_bin = os.environ.get("NGSPICE_BINARY")
    if env_bin:
        candidates.append(([env_bin], {}))

    opt_ng = "/opt/ngspice/ngspice"
    if os.path.isfile(opt_ng) and os.access(opt_ng, os.X_OK):
        ld_prev = os.environ.get("LD_LIBRARY_PATH", "")
        ld_val = f"/opt/ngspice/lib:{ld_prev}" if ld_prev else "/opt/ngspice/lib"
        candidates.append(([opt_ng], {"LD_LIBRARY_PATH": ld_val}))

    which_ng = shutil.which("ngspice")
    if which_ng:
        candidates.append(([which_ng], {}))

    for argv_prefix, extra_env in candidates:
        if _probe_cmd([*argv_prefix, "-v"], extra_env):
            _NGSPICE_CACHE[cache_key] = (argv_prefix, extra_env)
            return _NGSPICE_CACHE[cache_key]

    return None


def read_input(design_path):
    """Parse an ISPD 2010 clock benchmark specification."""
    sinks = {}
    wirelib = []
    buflib = {}
    blockages = []
    src = None
    bbox = None
    vdd = None
    var_vdd = None
    var_wire = None
    slew = None
    localskew = None
    localskew_dist = None
    num_simulation = None

    with open(design_path, encoding="utf-8", errors="replace") as fh:
        lines = [ln.strip() for ln in fh.read().splitlines() if ln.strip()]

    if not lines:
        raise ValueError("empty design file")
    b_parts = lines[0].split()
    if len(b_parts) != 4:
        raise ValueError("first line must be <llx> <lly> <urx> <ury>")
    bbox = tuple(float(x) for x in b_parts)

    i = 1
    while i < len(lines):
        w = lines[i].split()
        i += 1
        if w[0] == "source" and len(w) >= 5:
            src = dict(name=w[1], x=float(w[2]), y=float(w[3]), buf=w[4])
        elif w[0] == "num" and len(w) >= 3 and w[1] == "sink":
            for _ in range(int(w[2])):
                q = lines[i].split()
                i += 1
                sinks[q[0]] = (float(q[1]), float(q[2]), float(q[3]))
        elif w[0] == "num" and len(w) >= 3 and w[1] == "wirelib":
            for _ in range(int(w[2])):
                wirelib.append(lines[i].split()[0])
                i += 1
        elif w[0] == "num" and len(w) >= 3 and w[1] == "buflib":
            for _ in range(int(w[2])):
                q = lines[i].split()
                i += 1
                buflib[q[0]] = (q[1], q[2] == "1")
        elif w[0] == "nominal" and len(w) >= 3 and w[1] == "vdd":
            vdd = float(w[2])
        elif w[0] == "variation" and len(w) >= 3 and w[1] == "vdd":
            var_vdd = float(w[2])
        elif w[0] == "variation" and len(w) >= 3 and w[1] == "wire":
            var_wire = float(w[2])
        elif w[0] == "limit" and len(w) >= 3 and w[1] == "slew":
            slew = float(w[2])
        elif w[0] == "limit" and len(w) >= 3 and w[1] == "localskew":
            localskew = float(w[2])
        elif w[0] == "localskew" and len(w) >= 3 and w[1] == "distance":
            localskew_dist = float(w[2])
        elif w[0] == "num" and len(w) >= 3 and w[1] == "simulation":
            num_simulation = int(w[2])
        elif w[0] == "num" and len(w) >= 3 and w[1] == "blockage":
            for _ in range(int(w[2])):
                q = lines[i].split()
                i += 1
                blockages.append(tuple(float(x) for x in q[:4]))

    if (
        src is None
        or not sinks
        or slew is None
        or localskew is None
        or localskew_dist is None
        or not num_simulation
        or num_simulation < 1
    ):
        raise ValueError("incomplete benchmark header fields")

    return dict(
        bbox=bbox,
        source=src,
        sinks=sinks,
        wirelib=wirelib,
        buflib=buflib,
        vdd=vdd,
        var_vdd=var_vdd,
        var_wire=var_wire,
        slew=slew,
        localskew=localskew,
        localskew_dist=localskew_dist,
        num_simulation=num_simulation,
        blockages=blockages,
    )


def read_result(path):
    """Read declared clock.res sections using Perl's record boundaries and whitespace."""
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

        return dict(
            src_id=source[1],
            src_name=source[2],
            nodes=block("node"),
            sinknodes=block("sinknode"),
            wires=block("wire"),
            buffers=block("buffer"),
        )


def _shown(node):
    return node if node.isascii() else node.encode("latin-1").decode("utf-8", "replace")


def structure_problems(res):
    """Check topology, identifier, and numeric rules not enforced by eval2010v07.pl."""
    ids = [res["src_id"]]
    ids.extend(row[0] for row in res["nodes"] if row)
    ids.extend(row[0] for row in res["sinknodes"] if row)
    known = set(ids)
    undefined = sum(
        row[0] not in known or row[1] not in known
        for block in ("wires", "buffers")
        for row in res[block]
        if len(row) == 3
    )
    problems = []
    if undefined:
        problems.append(f"{undefined} wire/buffer endpoints name undefined nodes")

    spellings = {}
    for node in ids:
        if not NODE_ID.fullmatch(node):
            problems.append(f"node id {_shown(node)[:80]!r} must use ASCII letters, digits or _")
            break
        lower = node.lower()
        if lower.startswith("seg_node_") or node in {"__none__", "no_orig", "__internal__"}:
            problems.append(f"node id {_shown(node)[:80]!r} is reserved")
            break
        if spellings.setdefault(lower, node) != node:
            problems.append(
                f"node ids {_shown(spellings[lower])[:80]!r} and {_shown(node)[:80]!r} differ only by case"
            )
            break

    for row in res["nodes"]:
        if len(row) == 3 and any(
            COORDINATE.fullmatch(field) is None or not math.isfinite(float(field))
            for field in row[1:]
        ):
            problems.append(f"coordinates of node {_shown(row[0])[:80]!r} must be finite numbers")
            break

    sinks = [row[1] for row in res["sinknodes"] if len(row) == 2]
    if res["src_name"] in sinks:
        problems.append("a sinknode must name an input sink rather than the source id")
    if len(sinks) != len(set(sinks)):
        problems.append("each physical sink must appear in only one sinknode row")
    return problems


def simulator_reports(work, limit=65536):
    """Read the leading bytes of every *.wave file in work and work/TMP_SIMULATION."""
    reports = {}
    for subdir in ("", "TMP_SIMULATION"):
        folder = os.path.join(work, subdir) if subdir else work
        if not os.path.isdir(folder):
            continue
        for name in sorted(os.listdir(folder)):
            if not name.endswith(".wave"):
                continue
            rel = f"{subdir}/{name}" if subdir else name
            try:
                with open(os.path.join(folder, name), encoding="utf-8", errors="replace") as fh:
                    reports[rel] = fh.read(limit)
            except OSError:
                reports[rel] = ""
    return reports


def evaluator_exit_verdict(out_text, rc, waves, node_ids=()):
    """Classify bare-die exits caused by ngspice rejecting a malformed SPICE deck."""
    die = BARE_DIE.search(out_text or "")
    if rc in (0, None) or die is None or int(die.group(2)) not in NO_WAVEFORM_LINES:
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
                errors.append(lines[k + 1].strip())
        if not errors:
            continue
        culprits = sorted({str(i) for i in node_ids if i and UNPARSABLE_NODE_ID.search(str(i))})
        detail = {
            "kind": "simulation",
            "evaluator": die.group(0).strip(),
            "deck": name[: -len(".wave")] + ".spice",
            "simulator_errors": errors[:6],
            "note": "ngspice refused the netlist generated from clock.res and produced no waveform",
        }
        if culprits:
            detail["node_ids_the_simulator_cannot_parse"] = culprits[:8]
        return _invalid(detail)
    return None


def run_cmd(argv, timeout=None, cwd=None, env=None):
    with subprocess.Popen(
        argv,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        encoding="utf-8",
        errors="replace",
        cwd=cwd,
        env=env,
        start_new_session=True,
    ) as process:
        try:
            stdout, stderr = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.communicate()
            return None, None
        return stdout + stderr, process.returncode


def _evaluate(
    files,
    result_path,
    budget,
    ngspice_spec,
    extra_flags=(),
    prefix="i10_",
    wave_limit=65536,
):
    work = tempfile.mkdtemp(prefix=prefix)
    waves = {}
    try:
        shutil.copy(files["design"], os.path.join(work, files["base"]))
        shutil.copy(result_path, os.path.join(work, "result.res"))
        shutil.copy(MODELCARD, os.path.join(work, os.path.basename(MODELCARD)))
        for s in files["subckts"]:
            shutil.copy(s, os.path.join(work, os.path.basename(s)))

        argv_prefix, extra_env = ngspice_spec
        env = os.environ.copy()
        env.update(extra_env)
        if len(argv_prefix) == 1:
            env["NGSPICE_BINARY"] = shlex.quote(argv_prefix[0])
        else:
            wrapper = os.path.join(work, "_ngspice_wrap.sh")
            quoted = " ".join(shlex.quote(arg) for arg in argv_prefix)
            with open(wrapper, "w", encoding="utf-8") as wfh:
                wfh.write(f"#!/bin/sh\nexec {quoted} \"$@\"\n")
            os.chmod(wrapper, 0o755)
            env["NGSPICE_BINARY"] = shlex.quote(wrapper)

        cmd = [
            "perl",
            EVAL,
            "-f",
            "-v",
            "1",
            *extra_flags,
            files["base"],
            "result.res",
            os.path.basename(MODELCARD),
        ]
        out_text, rc = run_cmd(cmd, timeout=budget, cwd=work, env=env)
        waves = simulator_reports(work, limit=wave_limit)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return out_text, rc, waves


def _control_result(inp):
    """Build a minimal 1-inverter clock network outside all blockages for judge health verification."""
    code = (inp.get("wirelib") or [None])[0]
    inverter = next((key for key, (_sub, inv) in inp["buflib"].items() if inv), None)
    source = inp.get("source")
    if code is None or inverter is None or not inp["sinks"] or not source:
        return None
    sx, sy = int(source["x"]), int(source["y"])
    place = None
    for dx in range(1, 2002):
        cand_x = sx + dx
        if not any(
            llx <= cand_x <= urx and lly <= sy <= ury
            for llx, lly, urx, ury in inp["blockages"]
        ):
            place = (cand_x, sy)
            break
    if place is None:
        return None
    sinks = list(inp["sinks"])
    return (
        f"sourcenode 0 {source['name']}\n"
        f"num node 2\n"
        f"a {place[0]} {place[1]}\n"
        f"b {place[0]} {place[1]}\n"
        f"num sinknode {len(sinks)}\n"
        + "".join(f"s{k} {sink}\n" for k, sink in enumerate(sinks))
        + f"num wire {len(sinks) + 1}\n"
        + f"0 a {code}\n"
        + "".join(f"b s{k} {code}\n" for k in range(len(sinks)))
        + f"num buffer 1\na b {inverter}\n"
    )


def _control(files, inp, budget, ngspice_spec):
    text = _control_result(inp)
    if text is None:
        return "no verdict", "could not construct a minimal 1-buffer control network"
    with tempfile.TemporaryDirectory(prefix="i10ctl_") as folder:
        path = os.path.join(folder, "clock.res")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        out_text, rc, waves = _evaluate(
            files,
            path,
            budget,
            ngspice_spec,
            extra_flags=("-t", "1"),
            prefix="i10c_",
            wave_limit=CONTROL_WAVE_LIMIT,
        )
    if out_text is None:
        return "timeout", f"did not finish within its {budget} s judge budget"
    errors = [ln.strip() for ln in out_text.splitlines() if ERROR_LINE.match(ln)]
    scored = [ln.strip() for ln in out_text.splitlines() if SCORE_LINE.match(ln)]
    if not errors and not scored:
        return "no verdict", (
            f"ended with exit status {rc} without a score: "
            + out_text.strip()[-300:].replace("\n", " ")
        )
    if not any(DATA_TABLE.search(report) for report in waves.values()):
        return "no verdict", "gave no waveform: " + out_text.strip()[-300:].replace("\n", " ")
    return "verdict", errors[0] if errors else scored[-1]


def _case_or_tool_error(errors):
    location = re.compile(rf" at {re.escape(EVAL)} line (\d+)\b")
    for diagnostic in errors:
        if "missing ngspice column" in diagnostic:
            return diagnostic
        match = location.search(diagnostic)
        if match and (int(match[1]) in (63, 67) or 98 <= int(match[1]) <= 209):
            return diagnostic
    return None


def percentile_q(values, num, den):
    """Exact quantile estimator from ISPD 2010 official getFinalStatv1.pl (q100 / q4)."""
    s = sorted(float(v) for v in values)
    if not s:
        raise ValueError("empty simulation values")
    if len(s) == 1:
        return s[0]
    idx = int(((len(s) - 1) * num) // den)
    return (s[idx] + s[idx + 1]) / 2.0


def score(case, output_dir, spec):
    f = case_files(case)
    if not f or not os.path.isfile(f["design"]):
        return _err("JUDGE_ERROR", f"case input missing: {case.get('input')}")
    for path in (EVAL, MODELCARD, *f["subckts"]):
        if not os.path.isfile(path) or not os.access(path, os.R_OK):
            return _err("JUDGE_ERROR", f"required case or evaluator file missing or unreadable: {path}")
    if shutil.which("perl") is None:
        return _err("JUDGE_ERROR", "perl interpreter is unavailable")
    ngspice_spec = _resolve_ngspice()
    if ngspice_spec is None:
        return _err("JUDGE_ERROR", "ngspice simulator binary is unavailable")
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
    out_text, rc, waves = _evaluate(f, out, jt, ngspice_spec)

    lines = (out_text or "").splitlines()
    hard_errors = [
        ln.strip()
        for ln in lines
        if ERROR_LINE.match(ln) and not WLCS_MAX_ERROR.match(ln)
    ]
    sim_wlcs = []
    sim_nskew = []
    m = None
    for ln in lines:
        sm = SIM_LINE.match(ln)
        if sm:
            sim_nskew.append(float(sm.group("nskew")))
            sim_wlcs.append(float(sm.group("wlcs")))
            continue
        mm = SCORE_LINE.match(ln)
        if mm:
            m = mm

    if out_text is None:
        failure = f"did not finish within its {jt} s judge budget"
        before = _err("JUDGE_TIMEOUT", "eval2010v07.pl exceeded its judge budget")
    elif hard_errors:
        fault = _case_or_tool_error(hard_errors)
        if fault:
            return _err("JUDGE_ERROR", fault)
        if any("violation" in e or "cannot find" in e for e in hard_errors):
            kind = "constraint"
        elif any("blockage" in e for e in hard_errors):
            kind = "blockage"
        else:
            kind = "parse"
        detail = {"kind": kind, "errors": hard_errors[:8], "n_errors": len(hard_errors)}
        if parse_note:
            detail["format"] = parse_note
        return _invalid(detail)
    elif m is None or len(sim_wlcs) != inp["num_simulation"]:
        if rc not in (0, None):
            node_ids = (
                [res["src_id"]] + [r[0] for r in res["nodes"] + res["sinknodes"] if r]
                if res is not None
                else ()
            )
            refused = evaluator_exit_verdict(out_text, rc, waves, node_ids)
            if refused is not None:
                return refused
            before = _err(
                "JUDGE_ERROR",
                f"evaluator exited {rc} with no complete score: "
                + out_text.strip()[-300:].replace("\n", " "),
            )
        else:
            before = _err(
                "JUDGE_ERROR",
                f"evaluator completed {len(sim_wlcs)}/{inp['num_simulation']} simulations: "
                + out_text.strip()[-300:].replace("\n", " "),
            )
        failure = (
            f"ended with exit status {rc} ({len(sim_wlcs)}/{inp['num_simulation']} sims): "
            + out_text.strip()[-300:].replace("\n", " ")
        )
    else:
        if res is None:
            return _invalid(f"cannot verify {entry}: {parse_note}")
        return _scored(m, sim_wlcs, res, inp)

    what, why = _control(f, inp, jt, ngspice_spec)
    if what == "verdict":
        return _invalid(
            {
                "kind": "evaluation",
                "stage": "evaluation",
                "evaluator": failure,
                "exit": rc,
                "control": "on a 1-buffer control network built for this design, the evaluator answered: "
                + why,
            }
        )
    return _err(
        "JUDGE_TIMEOUT" if what == "timeout" else "JUDGE_ERROR",
        before["detail"] + f"; control evaluation on the same design {why}",
    )


def _scored(m, sim_wlcs, res, inp):
    if any(not math.isfinite(x) or x < 0.0 for x in sim_wlcs):
        return _invalid("non-finite or negative local clock skew reported by simulation")

    wlcs_p95 = percentile_q(sim_wlcs, 95, 100)
    wlcs_med = percentile_q(sim_wlcs, 2, 4)
    wlcs_mean = sum(sim_wlcs) / len(sim_wlcs)
    wlcs_min = min(sim_wlcs)
    wlcs_max = float(m.group("wlcs_max"))
    cap = float(m.group("cap"))

    if not math.isfinite(cap) or cap <= 0.0:
        return _invalid(f"invalid total clock capacitance: {cap}")

    detail = {
        "cap_fF": cap,
        "sink_cap_fF": float(m.group("scap")),
        "buf_cap_fF": float(m.group("bcap")),
        "wire_cap_fF": float(m.group("wcap")),
        "wlcs_p95_ps": round(wlcs_p95, 4),
        "wlcs_median_ps": round(wlcs_med, 4),
        "wlcs_mean_ps": round(wlcs_mean, 4),
        "wlcs_min_ps": round(wlcs_min, 4),
        "wlcs_max_ps": wlcs_max,
        "local_skew_limit_ps": inp["localskew"],
        "local_skew_distance_nm": inp["localskew_dist"],
        "num_simulations": len(sim_wlcs),
        "sinks": len(inp["sinks"]),
        "n_nodes": len(res["nodes"]),
        "n_buffers": len(res["buffers"]),
        "n_wires": len(res["wires"]),
    }
    if m.group("skew"):
        detail["max_nominal_skew_ps"] = float(m.group("skew"))

    if wlcs_p95 > inp["localskew"]:
        return _invalid(
            {
                "kind": "constraint",
                "constraint": "localskew_p95",
                "message": (
                    f"95th-percentile wLCS {wlcs_p95:.4f} ps exceeds limit localskew "
                    f"{inp['localskew']} ps"
                ),
                **detail,
            }
        )

    return dict(
        status="VALID",
        objective=cap,
        legal=True,
        spec_constraint_valid=True,
        detail=detail,
    )
