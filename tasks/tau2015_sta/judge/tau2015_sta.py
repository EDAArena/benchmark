"""TAU 2015 Contest on Incremental Timing and CPPR Analysis scoring adapter.

Streams `<design>.ops`, the trusted IBM Einstimer `<case>.output` golden file,
and the contestant's `timing.output` one query at a time, reproducing the
mathematical accuracy formula of official `goldenFileChecker.pl` (`Hu_TAU15_PPT.pdf`
Slide 32) while closing four syntax/anti-cheating gaps in the original Perl script:
  1. Anchored finite floating-point parsing (`FLOAT_RE`) so strings like `"error"`,
     `"-"` or `"e"` cannot match `/([0-9e\\-\\.\\+]+)/` and silently coerce to `0.0`.
  2. Strict premature-EOF and trailing-garbage rejection (`INVALID`) across both
     value queries and `report_worst_paths` blocks.
  3. Strict `Path 1..M` sequential index and exact `L` pin-transition line count
     validation for every reported path.
  4. Enforce `0 <= M <= K` on both response streams where `K` is the
     `-numPaths <K>` limit in `<design>.ops` (`K = 1` when `-numPaths` is omitted),
     preventing a solver from dumping thousands of unrequested paths to hit the
     `%pathsC` membership lookup.
"""

import math
import os
import re
import stat


ROOT = "/opt/eda-benchmark/evidence"
BASE = os.path.join(ROOT, "work/bench/tau2015_sta")

MODIFIER_VERBS = frozenset(
    {
        "insert_gate",
        "remove_gate",
        "repower_gate",
        "insert_net",
        "remove_net",
        "read_spef",
        "disconnect_pin",
        "connect_pin",
    }
)
VALUE_VERBS = frozenset({"report_at", "report_rat", "report_slack"})

FLOAT_RE = re.compile(
    r"^\s*([+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?)\s*$"
)
WORST_HDR_RE = re.compile(r"^\s*report_worst_paths\s+(\d+)\s*$")
PATH_HDR_RE = re.compile(
    r"^\s*Path\s+(\d+):\s+(RAT|Setup|Hold)\s+"
    r"([+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?)\s+"
    r"(\d+)\s+([EL])\s*$"
)
PIN_TRAN_RE = re.compile(r"^\s*(\S+)\s+([RF])\s*$")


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


def _resolve_dir(raw):
    if not raw:
        return None
    if os.path.isdir(raw):
        return raw
    if not os.path.isabs(raw):
        for prefix in (ROOT, os.path.dirname(os.path.dirname( os.path.dirname(BASE)))):
            cand = os.path.join(prefix, raw)
            if os.path.isdir(cand):
                return cand
    return None


def _resolve_file(raw):
    if not raw:
        return None
    if os.path.isfile(raw):
        return raw
    if not os.path.isabs(raw):
        for prefix in (ROOT, os.path.dirname(os.path.dirname(os.path.dirname(BASE)))):
            cand = os.path.join(prefix, raw)
            if os.path.isfile(cand):
                return cand
    return None


def value_accuracy_score(val_g, val_c, is_slack):
    """Exact TAU 2015 value accuracy bucket (`goldenFileChecker.pl` lines 97-125)."""
    if is_slack and val_g >= 0.0 and val_c >= 0.0:
        return 1.0
    diff = abs(val_g - val_c)
    if diff <= 0.1:
        return 1.0
    if diff <= 0.5:
        return 0.8
    if diff <= 1.0:
        return 0.5
    return 0.0


def _requested_num_paths(tokens):
    for i in range(1, len(tokens)):
        if tokens[i] == "-numPaths":
            if i + 1 >= len(tokens):
                raise ValueError("missing integer after -numPaths")
            return int(tokens[i + 1])
    return 1


def _read_path_block(fh, line_no_ref, role, ops_line_no, max_allowed):
    """Parse one `report_worst_paths` block from golden or contestant stream."""
    raw = fh.readline()
    if not raw:
        raise EOFError(
            f"{role} output ended prematurely before report_worst_paths response "
            f"(ops line {ops_line_no})"
        )
    line_no_ref[0] += 1
    hm = WORST_HDR_RE.match(raw)
    if not hm:
        raise ValueError(
            f"{role} line {line_no_ref[0]}: expected 'report_worst_paths <N>' "
            f"for ops line {ops_line_no}, got {raw.strip()[:80]!r}"
        )
    count = int(hm.group(1))
    if count > max_allowed:
        raise ValueError(
            f"{role} line {line_no_ref[0]}: reported {count} paths, exceeding "
            f"requested -numPaths limit {max_allowed} (ops line {ops_line_no})"
        )

    paths = {}
    for expected_idx in range(1, count + 1):
        pline = fh.readline()
        if not pline:
            raise EOFError(
                f"{role} output ended prematurely at Path {expected_idx}/{count} "
                f"(ops line {ops_line_no})"
            )
        line_no_ref[0] += 1
        pm = PATH_HDR_RE.match(pline)
        if not pm:
            raise ValueError(
                f"{role} line {line_no_ref[0]}: malformed Path header "
                f"{pline.strip()[:80]!r} (ops line {ops_line_no})"
            )
        pidx = int(pm.group(1))
        if pidx != expected_idx:
            raise ValueError(
                f"{role} line {line_no_ref[0]}: expected Path {expected_idx}, got Path {pidx}"
            )
        ptype = pm.group(2)
        pslack = float(pm.group(3))
        if not math.isfinite(pslack):
            raise ValueError(f"{role} line {line_no_ref[0]}: non-finite path slack")
        plen = int(pm.group(4))
        pmode = pm.group(5)
        if plen < 1:
            raise ValueError(
                f"{role} line {line_no_ref[0]}: path length must be >= 1, got {plen}"
            )

        nodes = []
        for step in range(1, plen + 1):
            nline = fh.readline()
            if not nline:
                raise EOFError(
                    f"{role} output ended prematurely in Path {pidx} pin {step}/{plen} "
                    f"(ops line {ops_line_no})"
                )
            line_no_ref[0] += 1
            nm = PIN_TRAN_RE.match(nline)
            if not nm:
                raise ValueError(
                    f"{role} line {line_no_ref[0]}: malformed path pin line "
                    f"{nline.strip()[:80]!r}"
                )
            nodes.append((nm.group(1), nm.group(2)))

        key = (ptype, pmode, tuple(nodes))
        paths[key] = pslack

    return paths


def evaluate_streams(ops_path, golden_path, contestant_path):
    """Stream-evaluate contestant output against ops and golden output."""
    val_queries = 0
    val_score_sum = 0.0
    val_buckets = [0, 0, 0, 0]  # H (1.0), M (0.8), L (0.5), Z (0.0)

    path_queries = 0
    path_max_sum = 0
    path_score_sum = 0.0
    path_matched_count = 0

    ops_line_no = 0
    g_line = [0]
    c_line = [0]

    with (
        open(ops_path, encoding="utf-8", errors="replace") as f_ops,
        open(golden_path, encoding="utf-8", errors="replace") as f_gold,
        open(contestant_path, encoding="latin-1") as f_cont,
    ):
        for raw_op in f_ops:
            tokens = raw_op.split()
            ops_line_no += 1
            if not tokens:
                continue
            verb = tokens[0]
            if verb in MODIFIER_VERBS:
                continue

            if verb in VALUE_VERBS:
                is_slack = verb == "report_slack"
                raw_g = f_gold.readline()
                if not raw_g:
                    return _err(
                        "JUDGE_ERROR",
                        f"golden output ended prematurely at ops line {ops_line_no}",
                    )
                g_line[0] += 1
                mg = FLOAT_RE.match(raw_g)
                if not mg:
                    return _err(
                        "JUDGE_ERROR",
                        f"malformed golden numeric at line {g_line[0]}: {raw_g.strip()[:60]!r}",
                    )
                val_g = float(mg.group(1))
                if not math.isfinite(val_g):
                    return _err("JUDGE_ERROR", f"non-finite golden numeric at line {g_line[0]}")

                raw_c = f_cont.readline()
                if not raw_c:
                    return _invalid(
                        f"output ended prematurely at line {c_line[0]} "
                        f"(missing response for {verb} at ops line {ops_line_no})"
                    )
                c_line[0] += 1
                mc = FLOAT_RE.match(raw_c)
                if not mc:
                    return _invalid(
                        f"line {c_line[0]}: expected floating-point value for {verb} "
                        f"(ops line {ops_line_no}), got {raw_c.strip()[:80]!r}"
                    )
                val_c = float(mc.group(1))
                if not math.isfinite(val_c):
                    return _invalid(f"line {c_line[0]}: non-finite numeric value")

                sc = value_accuracy_score(val_g, val_c, is_slack)
                val_queries += 1
                val_score_sum += sc
                if sc == 1.0:
                    val_buckets[0] += 1
                elif sc == 0.8:
                    val_buckets[1] += 1
                elif sc == 0.5:
                    val_buckets[2] += 1
                else:
                    val_buckets[3] += 1

            elif verb == "report_worst_paths":
                try:
                    req_k = _requested_num_paths(tokens)
                except ValueError as exc:
                    return _err("JUDGE_ERROR", f"malformed ops line {ops_line_no}: {exc}")
                try:
                    paths_g = _read_path_block(f_gold, g_line, "golden", ops_line_no, req_k)
                except (EOFError, ValueError) as exc:
                    return _err("JUDGE_ERROR", str(exc))

                try:
                    paths_c = _read_path_block(f_cont, c_line, "contestant", ops_line_no, req_k)
                except (EOFError, ValueError) as exc:
                    return _invalid(str(exc))

                path_queries += 1
                path_max_sum += len(paths_g)
                for key, slack_g in paths_g.items():
                    if key in paths_c:
                        path_matched_count += 1
                        s_acc = value_accuracy_score(slack_g, paths_c[key], True)
                        path_score_sum += 0.75 + 0.25 * s_acc
            else:
                return _err(
                    "JUDGE_ERROR",
                    f"unrecognized command {verb!r} in ops file at line {ops_line_no}",
                )

        if any(extra.strip() for extra in f_gold):
            return _err("JUDGE_ERROR", "unexpected trailing golden responses after the last query")
        for extra in f_cont:
            c_line[0] += 1
            if extra.strip():
                return _invalid(
                    f"unexpected trailing content at line {c_line[0]} after all ops queries: "
                    f"{extra.strip()[:80]!r}"
                )

    value_acc_pct = (100.0 * val_score_sum / val_queries) if val_queries > 0 else 100.0
    path_acc_pct = (100.0 * path_score_sum / path_max_sum) if path_max_sum > 0 else 100.0
    final_acc_pct = 0.5 * (value_acc_pct + path_acc_pct)

    detail = {
        "accuracy_pct": round(final_acc_pct, 5),
        "value_accuracy_pct": round(value_acc_pct, 5),
        "path_accuracy_pct": round(path_acc_pct, 5),
        "value_queries": val_queries,
        "value_high_count": val_buckets[0],
        "value_mid_count": val_buckets[1],
        "value_low_count": val_buckets[2],
        "value_zero_count": val_buckets[3],
        "path_queries": path_queries,
        "golden_paths": path_max_sum,
        "matched_paths": path_matched_count,
    }
    return dict(
        status="VALID",
        objective=round(final_acc_pct, 5),
        legal=True,
        spec_constraint_valid=True,
        detail=detail,
    )


def score(case, output_dir, spec):
    in_dir = _resolve_dir(case.get("input"))
    if not in_dir:
        return _err("JUDGE_ERROR", f"case input directory missing: {case.get('input')}")

    golden_path = _resolve_file(case.get("golden"))
    if not golden_path or not os.access(golden_path, os.R_OK):
        return _err("JUDGE_ERROR", f"golden output missing or unreadable: {case.get('golden')}")

    base = case.get("basename") or case.get("id") or os.path.basename(os.path.normpath(in_dir))
    tau_path = os.path.join(in_dir, f"{base}.tau2015")
    tim_path = os.path.join(in_dir, f"{base}.timing")
    ops_path = os.path.join(in_dir, f"{base}.ops")
    for required in (tau_path, tim_path, ops_path):
        if not os.path.isfile(required) or not os.access(required, os.R_OK):
            return _err("JUDGE_ERROR", f"required case file missing or unreadable: {required}")

    entry = spec["run"]["entry_output"]
    out_path = os.path.join(output_dir, entry)
    try:
        mode = os.lstat(out_path).st_mode
    except FileNotFoundError:
        return _err("NO_OUTPUT", f"submission wrote no {entry}")
    except PermissionError as error:
        return _invalid(f"cannot read {entry}: {error.strerror or error}")
    except OSError as error:
        return _err("JUDGE_ERROR", f"cannot inspect {entry}: {error}")
    if not stat.S_ISREG(mode):
        shape = "is a directory" if stat.S_ISDIR(mode) else "is not a regular file"
        return _invalid(f"{entry} {shape}; the judge reads one regular file named {entry}")
    if not os.access(out_path, os.R_OK):
        return _invalid(f"cannot read {entry}: permission denied")

    try:
        return evaluate_streams(ops_path, golden_path, out_path)
    except PermissionError as error:
        return _invalid(f"cannot read {entry}: {error.strerror or error}")
    except OSError as error:
        return _err("JUDGE_ERROR", f"I/O error during evaluation: {error}")
