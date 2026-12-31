#!/usr/bin/env python3
"""Judge one CPIPC 2025 Problem 3 submission (layout net tracing)."""
import argparse
import json
import os
import re
import signal
import stat
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))            # <evidence>/benchmark
HOST_JUDGE_DIR = os.path.join(ROOT, "..", "work/bench/cpipc2025_p03/judge")

# A control pair: a 120x120 square against itself (60.00) and against a
# copy shifted by 10 units (a diff count of at least 1).
CONTROL_ANSWER = "L4\n(-60,-60),(60,-60),(60,60),(-60,60)\n"
CONTROL_SAME = CONTROL_ANSWER
# Time allowed for the independent control run on the reference answer.
CONTROL_TIMEOUT_S = 300
ANSWER_UNREADABLE = "the checker could not read the answer file"
VERTEX = re.compile(rb"\(([+-]?[0-9]+),([+-]?[0-9]+)\)")
COORD_MIN, COORD_MAX = -(2 ** 31), 2 ** 31 - 1
SHORT_COORD = rb"[+-]?[0-9]{1,9}"
SHORT_PAIR = rb"\(" + SHORT_COORD + b"," + SHORT_COORD + rb"\)"
SHORT_RING = re.compile(SHORT_PAIR + rb"(?:[ \t]*,[ \t]*" + SHORT_PAIR + rb"){2,}[ \t\r\n]*")


def resolve_checker():
    """(AnswerChecker path, env) in the container (`/devtool`) or on the host."""
    override = os.environ.get("CPIPC25P3_CHECKER_DIR")
    for d in ([override] if override else []) + ["/devtool", HOST_JUDGE_DIR]:
        cand = os.path.join(d, "AnswerChecker")
        if d and os.path.isfile(cand):
            env = dict(os.environ)
            env["LD_LIBRARY_PATH"] = d + (":" + env["LD_LIBRARY_PATH"] if env.get("LD_LIBRARY_PATH") else "")
            return cand, env
    raise FileNotFoundError("AnswerChecker of CPIPC 2025 Problem 3 not found")


def run_checker(checker, env, answer, result, timeout):
    """(rc, stdout+stderr, elapsed_s, timed_out)."""
    t0 = time.monotonic()
    proc = subprocess.Popen([checker, "-ans", answer, "-res", result], env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            start_new_session=True, text=True, errors="replace")
    try:
        out, _ = proc.communicate(timeout=timeout)
        timed_out = False
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        out, _ = proc.communicate()
    return proc.returncode, out or "", round(time.monotonic() - t0, 2), timed_out


def parse(out):
    """The checker's text -> dict(score, diffs_total, layers, silent)."""
    layers, cur, diffs_total, score, silent = {}, None, 0, None, False
    for raw in out.splitlines():
        line = raw.strip()
        # Any name: a layer of the result that the answer does not have carries the
        # name the submission wrote (`M1: fail`, then `No answer`), and the line
        # after it belongs to that layer.
        m = re.match(r"^(.+?): (pass|fail)$", line)
        if m:
            cur = m.group(1)
            layers[cur] = dict(verdict=m.group(2), diffs=0, no_result=False)
            continue
        m = re.match(r"^compare error with (\d+) diffs", line)
        if m:
            n = int(m.group(1))
            diffs_total += n
            if cur is not None:
                layers[cur]["diffs"] += n
            continue
        if line in ("No result", "No answer"):
            # Measured: `No result` (a layer of the answer missing from the
            # result) scores 0. `No answer` (a layer in the result that the
            # answer does not have, e.g. an empty layer header) leaves the
            # score untouched -- an extra layer is free, a missing one is not.
            if cur is not None:
                layers[cur]["no_result" if line == "No result" else "no_answer"] = True
            elif line == "No result":
                silent = True
            continue
        m = re.match(r"^score: ([0-9.]+)", line)
        if m:
            score = float(m.group(1))
    return dict(score=score, diffs_total=diffs_total, layers=layers, silent=silent)


def polygon_twice_area(raw):
    """Check the coordinate record and return twice its signed area."""
    first = previous = None
    twice_area = vertices = end = 0
    for pair in VERTEX.finditer(raw):
        if raw[end:pair.start()].strip() != (b"," if vertices else b""):
            raise ValueError("expected comma-separated coordinate pairs")
        x, y = map(int, pair.groups())
        if not (COORD_MIN <= x <= COORD_MAX and COORD_MIN <= y <= COORD_MAX):
            raise ValueError("coordinate outside the signed 32-bit range")
        if previous is None:
            first = x, y
        else:
            twice_area += previous[0] * y - x * previous[1]
        previous = x, y
        end = pair.end()
        vertices += 1
    if vertices < 3 or raw[end:].strip():
        raise ValueError("expected a ring with at least three coordinate pairs")
    return twice_area + previous[0] * first[1] - first[0] * previous[1]


def result_layer_presence(path, answer_layers):
    """Check polygon records and find the answer layers with a nonempty ring."""
    remaining = set(answer_layers)
    present, current = {}, None
    with open(path, "rb") as stream:
        for line, raw in enumerate(stream, start=1):
            if raw[:1] != b"(":
                current = raw.decode("utf-8", "replace").rstrip()
                if current in remaining:
                    present.setdefault(current, False)
                continue
            if current is None:
                raise ValueError(f"polygon before the first layer on line {line}")
            needs_area = current in remaining
            if not needs_area and SHORT_RING.fullmatch(raw):
                continue
            try:
                area = polygon_twice_area(raw)
            except ValueError as exc:
                raise ValueError(f"invalid polygon record on line {line}") from exc
            if needs_area and area:
                present[current] = True
                remaining.remove(current)
    return present


def answer_layer_names(path):
    """The names of the layers of the answer file, in its order, read as the checker reads it."""
    names, seen = [], set()
    with open(path, "rb") as f:
        for raw in f:
            if raw[:1] == b"(":
                continue
            name = raw.decode("utf-8", "replace").rstrip()
            if name and name not in seen:
                seen.add(name)
                names.append(name)
    return names


def classify_silent(rc, out, result=None):
    """Why the checker printed no `score:` line: `(kind, reason)`."""
    text = out or ""
    if "Repeated result pattern" in text:
        return "malformed", "the result repeats a layer name; each layer name may appear on one line only"
    read_error = re.search(r"(?m)^(?:read (.+) failed!|Error occurred at (.+) open file failed\.)$", text)
    if read_error:
        path = read_error[1] or read_error[2]
        if result and os.path.abspath(path) == os.path.abspath(result):
            return "malformed", "the checker could not read the result file"
        return "checker", ANSWER_UNREADABLE
    if rc is not None and rc < 0:
        if rc == -signal.SIGKILL:
            return "checker", "the checker was killed by SIGKILL (signal 9)"
        try:
            name = signal.Signals(-rc).name
        except ValueError:
            name = "signal %d" % -rc
        return "checker", "the checker was killed by %s" % name
    return "checker", "the checker stopped without a verdict (exit %s)" % rc


def control(checker, env, d, timeout):
    """Does the checker work here at all? (True when both controls behave.)"""
    same = os.path.join(d, "ctl_same.txt")
    off = os.path.join(d, "ctl_off.txt")
    with open(same, "w") as f:
        f.write(CONTROL_SAME)
    # One polygon moved by 10 units in x: the same region shifted, compared
    # against the answer it must differ.
    with open(off, "w") as f:
        f.write("L4\n(-50,-60),(70,-60),(70,60),(-50,60)\n")
    a = os.path.join(d, "ctl_answer.txt")
    with open(a, "w") as f:
        f.write(CONTROL_ANSWER)
    rc1, o1, _, t1 = run_checker(checker, env, a, same, timeout)
    rc2, o2, _, t2 = run_checker(checker, env, a, off, timeout)
    p1, p2 = parse(o1), parse(o2)
    return (rc1 == 0 and rc2 == 0 and not t1 and not t2
            and p1["score"] == 60.0 and p2["score"] is not None
            and p2["score"] < 60.0 and p2["diffs_total"] >= 1)


def case_control(checker, env, answer, timeout=CONTROL_TIMEOUT_S):
    """The same checker on the same answer with the answer itself as the result."""
    rc, out, dt, timed_out = run_checker(checker, env, answer, answer, timeout)
    p = parse(out)
    if timed_out:
        return False, f"did not finish within its {timeout} s"
    if p["score"] is None:
        why = classify_silent(rc, out, result=None)[1]
        return False, f"gave no verdict ({why}): {(out or '').strip()[-200:]}"
    if rc or p["score"] != 60.0 or p["diffs_total"] != 0 or p["silent"]:
        return False, f"did not score the answer exactly (exit {rc}, score {p['score']}, {p['diffs_total']} differences)"
    return True, f"scored the answer replayed as the result: {p['score']:.2f} in {dt:.1f} s"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--answer", required=True)
    ap.add_argument("--result", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--timeout", type=int, default=None,
                    help="the checker's deadline in seconds, the organiser's limit on the evaluation where they stated "
                         "one; omitted, the checker runs to its end")
    ap.add_argument("--final", action="store_true",
                    help="the deadline in --timeout is the final scoring's, so a checker that does not finish within it "
                         "fails the result. Without it -- a deadline a development judge is "
                         "given -- that is no verdict on the result: the final judge has the rest.")
    a = ap.parse_args()

    def emit(**kw):
        with open(a.out, "w") as f:
            json.dump(kw, f, ensure_ascii=False)
        return 0

    answer, result = os.path.abspath(a.answer), os.path.abspath(a.result)
    if not os.path.isfile(answer):
        return emit(verdict="JUDGE_ERROR", reason=ANSWER_UNREADABLE)
    try:
        checker, env = resolve_checker()
        answer_layers = answer_layer_names(answer)
    except OSError as e:
        return emit(verdict="JUDGE_ERROR", reason=str(e))
    if not answer_layers:
        return emit(verdict="JUDGE_ERROR", reason="the answer file has no layers")

    try:
        shape = os.lstat(result)
    except FileNotFoundError:
        return emit(verdict="NO_OUTPUT", reason="result file is missing")
    except PermissionError:
        return emit(verdict="REJECTED", reason="the judge could not read the result file")
    except OSError as e:
        return emit(verdict="JUDGE_ERROR", reason=f"could not inspect the result file: {e}")
    if not stat.S_ISREG(shape.st_mode):
        return emit(verdict="REJECTED", reason="the result must be a regular file")
    if shape.st_size == 0:
        return emit(verdict="REJECTED", reason="result file is empty")
    with tempfile.TemporaryDirectory(prefix="cp25p3_judge_") as d:
        try:
            rc, out, dt, timed_out = run_checker(checker, env, answer, result, a.timeout)
        except OSError as e:
            return emit(verdict="JUDGE_ERROR", reason=f"could not start AnswerChecker: {e}")
        p = parse(out)
        failure = None
        if timed_out and not a.final:
            # A deadline that is not the final judge's (none is given unless a caller states one) says nothing
            # about the result: no verdict, as before the rule, and no control.
            return emit(verdict="JUDGE_TIMEOUT", reason="AnswerChecker exceeded its budget", elapsed_s=dt)
        if timed_out:
            failure = f"the checker did not finish on the result within its {a.timeout} s"
        elif p["score"] is None:
            # Not a verdict. Whose fault is it?
            kind, why = classify_silent(rc, out, result=result)
            if kind == "checker" and why != ANSWER_UNREADABLE:
                failure = why
            elif kind == "checker":
                # The answer is the case's own input, read before anything is compared.
                return emit(verdict="JUDGE_ERROR", reason=why, checker_exit=rc,
                            checker_output=out[-400:])
            else:
                # The checker's own refusal of the file. The control pair must
                # still pass, or the binary is broken here.
                if not control(checker, env, d, 300):
                    return emit(verdict="JUDGE_ERROR",
                                reason="AnswerChecker does not run here (control pair failed)",
                                checker_exit=rc, checker_output=out[-400:])
                return emit(verdict="REJECTED", reason=why, checker_exit=rc,
                            checker_output=out[-400:])
        if failure is not None:
            gave, words = case_control(checker, env, answer,
                                       CONTROL_TIMEOUT_S if a.timeout is None else min(CONTROL_TIMEOUT_S, a.timeout))
            if gave:
                return emit(verdict="REJECTED", reason=failure, stage="AnswerChecker",
                            checker_exit=rc, checker_output=out[-400:], control=words, elapsed_s=dt)
            return emit(verdict="JUDGE_TIMEOUT" if words.startswith("did not finish") else "JUDGE_ERROR",
                        reason=f"{failure}; the same checker on this answer with the answer itself "
                               f"as the result {words}",
                        checker_exit=rc, checker_output=out[-400:], elapsed_s=dt)
        # Leave the recovery window for the control when the checker runs out
        # of time. Only scan a result the checker actually compared.
        try:
            present = result_layer_presence(result, answer_layers)
        except PermissionError:
            return emit(verdict="REJECTED", reason="the judge could not read the result file")
        except OSError as e:
            return emit(verdict="JUDGE_ERROR", reason=f"could not read the result file: {e}")
        except ValueError as e:
            return emit(verdict="REJECTED", reason=str(e))
        no_result = sorted(l for l, v in p["layers"].items() if v.get("no_result"))
        empty = [layer for layer in answer_layers if present.get(layer) is False]
        absent = sorted(set(no_result) | {layer for layer in answer_layers if not present.get(layer)})
        if absent or p["silent"]:
            return emit(verdict="REJECTED",
                        reason="a layer of the answer is absent from the result",
                        layers=absent, empty_layers=empty,
                        score=p["score"], layers_detail=p["layers"])
        return emit(verdict="ACCEPTED", diffs=p["diffs_total"], score=p["score"],
                    layers=p["layers"], checker_exit=rc, elapsed_s=dt)


if __name__ == "__main__":
    sys.exit(main())
