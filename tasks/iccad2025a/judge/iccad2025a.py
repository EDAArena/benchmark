"""Scoring adapter for ICCAD 2025 Problem A -- Hardware Trojan Detection on Gate-Level Netlist.

Given a flattened gate-level Verilog netlist (2-input primitive gates
``and/or/nand/nor/xor/xnor``, 1-input ``not/buf``, and ``dff`` flip-flops),
classify whether the netlist is ``TROJANED`` or ``NO_TROJAN`` and, if
``TROJANED``, list all gate instance names belonging to the hardware Trojan.

## Official scoring formula (Section 4 of A_20250729.pdf)

  * Misclassification (``NO_TROJAN`` on a Trojaned netlist, or ``TROJANED`` on
    a Trojan-free netlist): **0.0 points** (valid format, zero score).
  * Correct ``NO_TROJAN`` on a Trojan-free netlist: **2.0 points**.
  * Correct ``TROJANED`` on a Trojaned netlist: **2.0 + F1**, where
    ``F1 = 2 * TP / (2 * TP + FP + FN)`` over the exact set of Trojan gate
    instance names (``0.0`` if ``TP == 0``).
  * Higher is better; final score sums points across all 60 hidden testcases.

## Hardened validation

  * Trusted netlist and golden label file are checked FIRST (`JUDGE_ERROR` if missing).
  * Output path checked via `lstat`: missing -> `NO_OUTPUT`; directory / FIFO /
    symlink / empty -> `INVALID`.
  * Strict output format per Section 3.3:
      - ``NO_TROJAN`` (single non-empty line, no trailing records), OR
      - ``TROJANED``, ``TROJAN_GATES``, zero or more gate instance names (one
        token per line, each must be a declared gate/dff instance in the input
        netlist, no duplicates), ``END_TROJAN_GATES`` (no trailing records).
"""
import os
import re
import stat

ROOT = "/opt/eda-benchmark/evidence"
BASE = os.path.join(ROOT, "work/bench/iccad2025a")

GATE_INST = re.compile(
    r"^\s*(?:and|or|nand|nor|xor|xnor|not|buf|dff)\s+([A-Za-z0-9_\\$]+)\s*\(",
    re.MULTILINE,
)


def _err(status, detail, objective=None):
    return dict(status=status, objective=objective, legal=None,
                spec_constraint_valid=None, detail=detail)


def _invalid(reason):
    return dict(status="INVALID", objective=None, legal=False,
                spec_constraint_valid=False,
                detail={"kind": "output_format", "reason": str(reason)})


def _parse_golden(path):
    with open(path, encoding="utf-8", errors="replace") as f:
        lines = [ln.strip() for ln in f if ln.strip()]
    if not lines:
        raise ValueError("empty golden label file")
    if lines[0] == "NO_TROJAN":
        if len(lines) != 1:
            raise ValueError("unexpected lines after NO_TROJAN in golden file")
        return False, set()
    if lines[0] == "TROJANED":
        if len(lines) < 3 or lines[1] != "TROJAN_GATES" or lines[-1] != "END_TROJAN_GATES":
            raise ValueError("malformed TROJANED golden file")
        return True, set(lines[2:-1])
    raise ValueError(f"unknown golden verdict header: {lines[0]!r}")


def _parse_submission(path, valid_gates):
    with open(path, encoding="utf-8", errors="replace") as f:
        lines = [ln.strip() for ln in f if ln.strip()]
    if not lines:
        raise ValueError("submitted output file is empty")
    verdict = lines[0]
    if verdict == "NO_TROJAN":
        if len(lines) != 1:
            raise ValueError("NO_TROJAN output must not contain extra lines")
        return False, set()
    if verdict == "TROJANED":
        if len(lines) < 3 or lines[1] != "TROJAN_GATES" or lines[-1] != "END_TROJAN_GATES":
            raise ValueError(
                "TROJANED output must follow TROJANED / TROJAN_GATES / <gates...> / END_TROJAN_GATES"
            )
        predicted = set()
        for idx, tok in enumerate(lines[2:-1], 3):
            if len(tok.split()) != 1:
                raise ValueError(f"expected single gate instance name on non-empty line {idx}")
            if tok not in valid_gates:
                raise ValueError(f"unknown gate instance {tok!r} not found in input netlist")
            if tok in predicted:
                raise ValueError(f"duplicate gate instance {tok!r} in TROJAN_GATES")
            predicted.add(tok)
        return True, predicted
    raise ValueError(f"first line must be TROJANED or NO_TROJAN, got {verdict[:60]!r}")


def _resolve_case_files(case):
    raw_in = case.get("input")
    if raw_in and os.path.isabs(raw_in):
        v_path = raw_in
    else:
        base_name = case.get("basename") or (case["id"] + ".v" if case.get("id") else None)
        v_path = os.path.join(BASE, base_name) if base_name else None
    raw_gold = case.get("golden")
    if raw_gold and os.path.isabs(raw_gold):
        g_path = raw_gold
    else:
        g_name = case.get("golden_basename") or (case["id"] + ".golden.txt" if case.get("id") else None)
        g_path = os.path.join(BASE, g_name) if g_name else None
    return v_path, g_path


def score(case, output_dir, spec):
    v_path, g_path = _resolve_case_files(case)
    if not v_path or not os.path.isfile(v_path):
        return _err("JUDGE_ERROR", f"case netlist missing: {v_path}")
    if not g_path or not os.path.isfile(g_path):
        return _err("JUDGE_ERROR", f"case golden label missing: {g_path}")

    try:
        with open(v_path, encoding="utf-8", errors="replace") as vf:
            v_text = vf.read()
        valid_gates = set(GATE_INST.findall(v_text))
        if not valid_gates:
            raise ValueError("no gate instances found in input netlist")
        gold_trojaned, gold_gates = _parse_golden(g_path)
        if gold_trojaned and (not gold_gates or not gold_gates <= valid_gates):
            raise ValueError("reference labels must name gates in this netlist")
    except (OSError, ValueError) as exc:
        return _err("JUDGE_ERROR", f"failed to read trusted case data: {exc}")

    entry = spec["run"]["entry_output"]
    out_path = os.path.join(output_dir, entry)
    try:
        info = os.lstat(out_path)
    except FileNotFoundError:
        return _err("NO_OUTPUT", f"submission wrote no {entry}")
    except PermissionError as exc:
        return _invalid(f"cannot read {entry}: {exc}")
    except OSError as exc:
        return _err("JUDGE_ERROR", f"cannot inspect {entry}: {exc}")

    if stat.S_ISDIR(info.st_mode):
        return _invalid(f"{entry} is a directory, not a regular file")
    if not stat.S_ISREG(info.st_mode):
        return _invalid(f"{entry} is not a regular file")
    if info.st_size == 0:
        return _invalid(f"{entry} is empty")

    try:
        pred_trojaned, pred_gates = _parse_submission(out_path, valid_gates)
    except PermissionError as exc:
        return _invalid(f"cannot read {entry}: {exc}")
    except OSError as exc:
        return _err("JUDGE_ERROR", f"cannot read {entry}: {exc}")
    except ValueError as exc:
        return _invalid(exc)

    if pred_trojaned != gold_trojaned:
        return dict(
            status="VALID",
            objective=0.0,
            legal=True,
            spec_constraint_valid=True,
            detail={
                "classification_correct": False,
                "predicted": "TROJANED" if pred_trojaned else "NO_TROJAN",
                "expected": "TROJANED" if gold_trojaned else "NO_TROJAN",
                "points": 0.0,
                "f1": 0.0,
            },
        )

    if not gold_trojaned:
        return dict(
            status="VALID",
            objective=2.0,
            legal=True,
            spec_constraint_valid=True,
            detail={
                "classification_correct": True,
                "predicted": "NO_TROJAN",
                "expected": "NO_TROJAN",
                "points": 2.0,
                "f1": None,
            },
        )

    tp = len(pred_gates & gold_gates)
    fp = len(pred_gates - gold_gates)
    fn = len(gold_gates - pred_gates)
    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = (2.0 * tp) / (2 * tp + fp + fn) if (2 * tp + fp + fn) else 0.0
    points = 2.0 + f1
    return dict(
        status="VALID",
        objective=points,
        legal=True,
        spec_constraint_valid=True,
        detail={
            "classification_correct": True,
            "predicted": "TROJANED",
            "expected": "TROJANED",
            "tp": tp,
            "fp": fp,
            "fn": fn,
            "precision": precision,
            "recall": recall,
            "f1": f1,
            "points": points,
        },
    )
