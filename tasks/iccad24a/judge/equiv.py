#!/usr/bin/env python3
"""Functional equivalence check for ICCAD 2024 Problem A netlists.

Why this exists
---------------
The contest's own cost estimator does **not** check equivalence.  Feed it a
netlist whose logic is broken and it prints a perfectly ordinary cost:

    and_1 g6(y5,y6,o)  ->  and_1 g6(y1,y2,o)     # output o disconnected
    cost_estimator_2 ... -> cost = 3.905931       # rc=0, no complaint

The statement says a non-equivalent netlist scores zero, but that ruling is
made by the contest, not by the shipped tool.  A scoring adapter that trusts
the estimator therefore accepts functional corruption and reports a *better*
cost for it, which is exactly the failure mode that makes a benchmark invalid.

How the check works
-------------------
1. Parse both netlists as Verilog with yosys, resolving library cells through a
   synthesised behavioural model of the cell library (`cell_type` -> primitive).
2. Flatten each to a single module and reduce it to an AIG.
3. Compare the two networks with ABC `cec`.

`cec` is used rather than `&cec`: on the same inputs `&cec` reported two
patently different networks (a buffer and an inverter) as equivalent, while
`cec` caught both that case and a single flipped gate in a 77-gate design.

The module and its scalar port interface are compared before the candidate
is synthesized. Yosys checks that the resolved network is well-defined;
ABC distinguishes an inequivalent circuit from a comparison with no verdict.

Usage:
  equiv.py --gold design.v --gate out.v --library lib.json [--json]
  equiv.py --selftest
"""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

YOSYS = os.environ.get("YOSYS", "yosys")
ABC = os.environ.get("ABC", "yosys-abc")   # Debian ships ABC as yosys-abc

# Primitive semantics, used to build a behavioural stand-in for each library
# cell so that yosys can flatten a cell-level netlist.
BINOPS = {"and": "&", "or": "|", "nand": "~&", "nor": "~|", "xor": "^",
          "xnor": "~^"}


def load_library(path):
    """cell_name -> (cell_type, arity).  The file is JSON-like but may carry a
    trailing comment or bare float, so fall back to a forgiving parse."""
    with open(path, encoding="utf-8") as f:
        text = f.read()
    try:
        doc = json.loads(text)
    except json.JSONDecodeError:
        doc = json.loads(text[:text.rindex("}") + 1])
    out = {}
    for c in doc["cells"]:
        t = c["cell_type"]
        out[c["cell_name"]] = (t, 1 if t in ("buf", "not") else 2)
    return out


def write_libmap(lib, path):
    """A Verilog module per library cell that implements its primitive."""
    lines = []
    for name, (t, arity) in sorted(lib.items()):
        if arity == 1:
            body = "A" if t == "buf" else "~A"
            lines.append(f"module {name}(A, Y);\n  input A;\n  output Y;\n"
                         f"  assign Y = {body};\nendmodule\n")
        else:
            lines.append(f"module {name}(A, B, Y);\n  input A, B;\n  output Y;\n"
                         f"  assign Y = A {BINOPS[t]} B;\nendmodule\n")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


_COMMENT = re.compile(r"//[^\n]*|/\*.*?(?:\*/|\Z)", re.S)
_HEADER = re.compile(r"\s*module\s+([A-Za-z_][A-Za-z_0-9$]*)\s*\(([^;]*)\)\s*;")
_DECLARATION = re.compile(r"\b(input|output)\s+([^;]+);")
_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z_0-9$]*")
CONTROL_SECONDS = 30      # a control's own budget, which decides whose a failure is and fails nobody for time
GATE_STARTED = "checking submitted netlist"


def read_interface(path):
    """Read the flat module's interface, ignoring comments and formatting."""
    # Comments can contain bytes from any encoding. Interface identifiers are ASCII.
    with open(path, encoding="utf-8", errors="surrogateescape") as handle:
        source = _COMMENT.sub(" ", handle.read())
    header = _HEADER.match(source)
    if not header:
        raise ValueError("expected a flat module with a non-ANSI header")

    def names(declaration):
        ports = tuple(name.strip() for name in declaration.split(","))
        if not all(_IDENTIFIER.fullmatch(name) for name in ports):
            raise ValueError("expected scalar primary port declarations")
        return ports

    topology = {"input": [], "output": []}
    for decl in _DECLARATION.finditer(source, header.end()):
        direction, declaration = decl.groups()
        topology[direction].extend(names(declaration))
    return header[1], names(header[2]), tuple(topology["input"]), tuple(topology["output"])


def to_aig(yosys, netlist, top, libmap, out_aig, log_path, timeout):
    """Synthesize one structurally defined combinational netlist."""
    script = (
        f"read_verilog {libmap.name}; "
        f"read_verilog {netlist.name}; "
        f"hierarchy -check -top {top}; "
        "proc; flatten; opt_clean; check -assert; opt -fast; "
        f"aigmap; opt -fast; write_aiger -zinit {out_aig.name}"
    )
    p = subprocess.run([yosys, "-q", "-p", script], cwd=libmap.parent,
                       capture_output=True, text=True, errors="replace", timeout=timeout)
    log = p.stdout + p.stderr
    with open(log_path, "w", encoding="utf-8") as handle:
        handle.write(log)
    if p.returncode != 0:
        first = next((line for line in log.splitlines() if "ERROR" in line), "yosys failed")
        return None, first.strip()
    if not os.path.isfile(out_aig):
        return None, "yosys wrote no AIG"
    with open(out_aig, "rb") as handle:
        header = handle.readline().decode("ascii", "replace").split()
    if len(header) < 6 or header[0] != "aig":
        return None, "malformed AIG header"
    return True, header[5]


def compare(abc, gold_aig, gate_aig, timeout):
    """Plain ABC CEC with an explicit verdict or an inconclusive result."""
    p = subprocess.run([abc, "-c", f"cec {gold_aig.name} {gate_aig.name}"], cwd=gold_aig.parent,
                       capture_output=True, text=True, errors="replace", timeout=timeout)
    lines = (p.stdout + p.stderr).strip().splitlines()
    if p.returncode == 0:
        for line in lines:
            if re.match(r"^Networks are equivalent[. ]", line):
                return True, "equivalent"
            if re.match(r"^Networks are NOT EQUIVALENT[. ]", line):
                return False, line
    return None, lines[-1] if lines else f"ABC produced no verdict (exit {p.returncode})"


def run_stage(tool, *args, timeout):
    try:
        result, detail = tool(*args, timeout=timeout)
        return result, detail, False
    except subprocess.TimeoutExpired:
        return None, f"tool exceeded {timeout:.0f} s", True
    except OSError as error:
        return None, str(error), False


def failed_stage(stage, detail, timed_out, control):
    works, control_detail, _ = control
    status = f"{stage}_{'TIMEOUT' if timed_out else 'FAILED'}"
    return dict(equivalent=False if works is True else None, status=status,
                detail=f"{detail}; control: {control_detail}")


def check(gold, gate, library, progress=False):
    """Compare the submitted netlist against the input without a proof deadline."""
    try:
        lib = load_library(library)
        gold_name, *gold_ports = read_interface(gold)
        yosys = shutil.which(YOSYS)
        abc = shutil.which(ABC)
        if not yosys or not abc:
            raise ValueError(f"tool not available: {YOSYS if not yosys else ABC}")
        yosys, abc = os.path.abspath(yosys), os.path.abspath(abc)
    except (OSError, ValueError, KeyError, TypeError) as error:
        return dict(equivalent=None, status="GOLD_INPUT_FAILED", detail=str(error))

    with tempfile.TemporaryDirectory(prefix="equiv_") as directory:
        tmp = Path(directory)
        # Keep host paths out of the Yosys and ABC command languages.
        gold_file, gate_file = tmp / "gold.v", tmp / "gate.v"
        gold_file.symlink_to(Path(gold).absolute())
        gate_file.symlink_to(Path(gate).absolute())
        libmap = tmp / "libmap.v"
        write_libmap(lib, libmap)
        gold_aig = tmp / "gold.aig"
        gate_aig = tmp / "gate.aig"
        gold_ok, gold_detail, timed_out = run_stage(
            to_aig, yosys, gold_file, gold_name, libmap, gold_aig, tmp / "gold.log", timeout=None)
        if gold_ok is not True:
            return dict(equivalent=None, status="GOLD_SYNTH_TIMEOUT" if timed_out else "GOLD_SYNTH_FAILED",
                        detail=gold_detail)

        if progress:
            print(GATE_STARTED, flush=True)
        try:
            gate_name, *gate_ports = read_interface(gate)
        except (PermissionError, FileNotFoundError, IsADirectoryError, ValueError, MemoryError) as error:
            return dict(equivalent=False, status="OUTPUT_INTERFACE", detail=f"cannot read output interface: {error}")
        except OSError as error:
            return dict(equivalent=None, status="OUTPUT_READ_FAILED", detail=str(error))
        if gate_name != gold_name:
            return dict(equivalent=False, status="OUTPUT_INTERFACE",
                        detail=f"top-module name must be {gold_name}, got {gate_name}")
        if gate_ports != gold_ports:
            return dict(equivalent=False, status="OUTPUT_INTERFACE",
                        detail="primary port names, declaration order, and module port order must match the input")

        gate_ok, gate_detail, timed_out = run_stage(
            to_aig, yosys, gate_file, gate_name, libmap, gate_aig, tmp / "gate.log", timeout=None)
        if gate_ok is not True:
            # Gold was synthesized with the case library. Check that the same
            # synthesizer still works after the candidate failed.
            reference = tmp / "reference.v"
            reference.write_text("module reference(a,b,y); input a,b; output y; and g(y,a,b); endmodule\n")
            control = run_stage(to_aig, yosys, reference, "reference", libmap, tmp / "control.aig",
                                tmp / "control.log", timeout=CONTROL_SECONDS)
            return failed_stage("GATE_SYNTH", gate_detail, timed_out, control)

        equivalent, detail, timed_out = run_stage(compare, abc, gold_aig, gate_aig, timeout=None)
        if equivalent is None:
            control = run_stage(compare, abc, gold_aig, gold_aig, timeout=CONTROL_SECONDS)
            return failed_stage("COMPARE", detail, timed_out, control)
        return dict(equivalent=equivalent, status="EQUIVALENT" if equivalent else "NOT_EQUIVALENT",
                    detail=detail, top=gold_name, gold_ands=gold_detail, gate_ands=gate_detail)


def selftest():
    """The check must accept equivalent rewrites and reject broken ones."""
    lib = {"and_1": ("and", 2), "and_5": ("and", 2),
           "or_1": ("or", 2), "or_5": ("or", 2),
           "xor_1": ("xor", 2), "xor_3": ("xor", 2)}
    base = ("module t(a, b, c, o);\n input a, b, c;\n output o;\n"
            " {cell} g0({p});\n {cell} g1({p2});\n {cell} g2({o});\nendmodule\n")
    # The test circuit must contain no absorbing identities, or a "broken"
    # variant that merely rewires one input can still compute the same
    # function: with o = (a & b & c) & c, swapping in `a` changes nothing
    # because every path already contains a, b and c.  An earlier version of
    # this selftest used exactly such a circuit and its negative case passed,
    # which is how a check that catches nothing can look healthy.
    good = ("module t(a, b, c, d, o);\n input a, b, c, d;\n output o;\n"
            " and_1 g0(a,b,y1);\n or_1  g1(y1,c,y2);\n xor_1 g2(y2,d,o);\nendmodule\n")
    # same function, different cell of the same type
    rew = (good.replace("and_1 g0", "and_5 g0").replace("or_1  g1", "or_5  g1")
               .replace("xor_1 g2", "xor_3 g2"))
    # broken: the final xor takes the wrong operand
    brk = good.replace("xor_1 g2(y2,d,o);", "xor_1 g2(y2,c,o);")
    # broken: the last gate is driven by two primary inputs, disconnecting the
    # logic entirely -- a different mistake from the one above
    brk2 = good.replace("xor_1 g2(y2,d,o);", "xor_1 g2(a,b,o);")
    cases = [("equivalent rewrite", rew, True),
             ("wrong final operand", brk, False),
             ("output from wrong cone", brk2, False)]
    with tempfile.TemporaryDirectory(prefix="equiv_st_") as tmp:
        libp = os.path.join(tmp, "lib.json")
        cells = [dict(cell_name=k, cell_type=v[0]) for k, v in lib.items()]
        json.dump({"information": {"cell_num": str(len(cells))}, "cells": cells},
                  open(libp, "w"))
        gold = os.path.join(tmp, "gold.v")
        open(gold, "w").write(good)
        results = []
        for label, text, want in cases:
            path = os.path.join(tmp, "gate.v")
            open(path, "w").write(text)
            r = check(gold, path, libp)
            got = r["equivalent"]
            ok = got is want
            results.append(ok)
            print(f"  [{'PASS' if ok else 'FAIL'}] {label}: "
                  f"expected {want}, got {got} ({r['status']} {r.get('detail','')[:60]})")
        # a netlist referencing an unknown cell must fail, not silently pass
        bad = os.path.join(tmp, "bad.v")
        open(bad, "w").write(good.replace("and_1 g0", "and_Z g0"))
        r = check(gold, bad, libp)
        ok = r["equivalent"] is False
        results.append(ok)
        print(f"  [{'PASS' if ok else 'FAIL'}] unknown cell rejected "
              f"({r['status']})")
    print(f"{sum(results)}/{len(results)} passed")
    return 0 if all(results) else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--gold")
    ap.add_argument("--gate")
    ap.add_argument("--library")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--progress", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    if a.selftest:
        return selftest()
    if not (a.gold and a.gate and a.library):
        ap.error("--gold, --gate and --library are required")
    r = check(a.gold, a.gate, a.library, progress=a.progress)
    if a.json:
        print(json.dumps(r, ensure_ascii=False))
    else:
        print(f"{r['status']}: {r['detail']}")
    return 0 if r["equivalent"] else 1


if __name__ == "__main__":
    sys.exit(main())
