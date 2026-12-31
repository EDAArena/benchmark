#!/usr/bin/env python3
"""Sealed judge -- combinational single stuck-at ATPG.

    judge.py --netlist <circuit.v> --vectors <patterns.txt> --result <out.json>

Reads the frozen gate-level netlist and a submission's pattern set, enumerates
the uncollapsed pin-level fault list itself, simulates every vector against
every fault, and writes how many faults the set detects. It never reads a
coverage number from the submission.

## Why the fault list is enumerated here, not shipped

The denominator is the benchmark's definition, so it must not depend on a file
the submission or the adapter could influence. `judge_core.enumerate_pin_faults`
is the single enumerator; `evidence/audit/atpg_prototype/fault_lists/` holds
the same lists with SHA-256 for the frozen circuits so a third party can
check the judge's count against a published artifact. This file records the
list's SHA-256 in its verdict, which is how that comparison is made mechanical.

## Verdict vocabulary

    ACCEPTED  every pattern parsed and the whole set was scored
    REJECTED  the pattern set is malformed
    ERROR     the judge could not complete the evaluation

`fc` is `detected / faults_total`. Equivalent faults stay in the denominator:
`detected` cannot exceed `faults_total`, and a fault proven equivalent by SAT
is recorded separately in the evidence trail, never removed here.
"""
import argparse
from contextlib import closing
import errno
import hashlib
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import judge_core  # noqa: E402


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class PatternError(ValueError):
    pass


def _read_rows(path):
    """Yield the header followed by validated pattern strings."""
    declared = None
    seen_row = False
    with open(path, encoding="utf-8") as stream:
        for lineno, raw in enumerate(stream, 1):
            line = raw.rstrip("\n")
            if not line.strip() or line.startswith("#"):
                continue
            if line.startswith("pi_list") and line.split(maxsplit=1)[0] == "pi_list":
                if declared is not None:
                    raise PatternError(f"line {lineno}: second pi_list header")
                declared = line.split()[1:]
                if not declared:
                    raise PatternError(f"line {lineno}: pi_list names no inputs")
                yield declared
                continue
            if declared is None:
                raise PatternError(f"line {lineno}: pattern before pi_list")
            if len(line) != len(declared):
                raise PatternError(f"line {lineno}: width {len(line)} != {len(declared)} inputs")
            if line.count("0") + line.count("1") != len(line):
                bad = sorted(set(line) - {"0", "1"})
                raise PatternError(f"line {lineno}: illegal {bad!r}")
            seen_row = True
            yield line
    if declared is None:
        raise PatternError("no pi_list header")
    if not seen_row:
        raise PatternError("no vectors")


def _read_vectors(path):
    with closing(_read_rows(path)) as rows:
        declared = next(rows)
        return declared, [dict(zip(declared, map(int, row))) for row in rows]


def _pattern_batches(rows, declared, summary):
    batch = []
    recent = set()
    for row in rows:
        summary["vectors"] += 1
        if row in recent:
            continue
        if len(recent) >= 8192:
            recent.clear()
        recent.add(row)
        batch.append(dict(zip(declared, map(int, row))))
        if len(batch) == 1024:
            yield batch
            batch = []
    if batch:
        yield batch


def run(netlist_path, vectors_path, output_read_marker=None):
    try:
        with open(netlist_path) as netlist:
            c = judge_core.parse_cell_netlist(netlist.read())
    except Exception as e:                        # noqa: BLE001
        return {"verdict": "ERROR", "reason": f"netlist: {type(e).__name__}: {e}"}

    if output_read_marker is not None:
        Path(output_read_marker).touch()

    summary = {"vectors": 0}
    try:
        with closing(_read_rows(vectors_path)) as rows:
            declared = next(rows)
            if list(declared) != list(c.inputs):
                return {"verdict": "REJECTED", "reason": "pi_list does not match netlist primary inputs"}
            detected = judge_core.detect_pin_batches(c, _pattern_batches(rows, declared, summary))
    except (PatternError, UnicodeError) as e:
        return {"verdict": "REJECTED", "reason": str(e)}
    except Exception as e:                        # noqa: BLE001
        error = {"verdict": "ERROR", "reason": f"simulation: {type(e).__name__}: {e}"}
        if isinstance(e, OSError) and e.errno == errno.EIO:
            error["error_kind"] = "system_io"
        return error

    faults = judge_core.enumerate_pin_faults(c)
    # A stable digest of the list this run scored against.  Sorting makes the
    # digest independent of enumeration order, so it can be compared with the
    # published `fault_lists/*.faults` files, which are sorted.
    canon = "\n".join(f"{lab} sa{val}" for lab, val in sorted(set(faults)))
    fault_sha = hashlib.sha256((canon + "\n").encode()).hexdigest()

    n = len(faults)
    return {"verdict": "ACCEPTED",
            "faults_total": n,
            "detected": len(detected),
            "fc": len(detected) / n if n else 0.0,
            "fault_list_sha256": fault_sha,
            "judge_sha256": _sha256(os.path.join(
                os.path.dirname(os.path.abspath(__file__)), "judge_core.py")),
            "vectors": summary["vectors"]}


def main(argv):
    ap = argparse.ArgumentParser()
    ap.add_argument("--netlist", required=True)
    ap.add_argument("--vectors", required=True)
    ap.add_argument("--result", required=True)
    ap.add_argument("--output-read-marker", help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    try:
        verdict = run(a.netlist, a.vectors, a.output_read_marker)
    except Exception as e:                        # noqa: BLE001
        verdict = {"verdict": "ERROR", "reason": f"{type(e).__name__}: {e}"}
    try:
        with open(a.result, "w") as f:
            json.dump(verdict, f, indent=1)
    except OSError as e:
        print(f"could not write the verdict: {e}", file=sys.stderr)
        return os.EX_IOERR
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
