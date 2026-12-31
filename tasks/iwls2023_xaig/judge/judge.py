#!/usr/bin/env python3
"""IWLS 2023 XAIG logic-synthesis judge -- structural check + exact exhaustive simulation.

Every IWLS 2023 XAIG benchmark (`ex00`..`ex99`) is a completely specified
multi-output Boolean function with 6 to 16 inputs (`<= 65,536` input patterns),
so exhaustive simulation over all `2^n` input patterns is a complete
mathematical proof of functional equivalence.

Checks in order:
  1. Binary AIGER (`aig`) header, output literals, binary AND deltas, and
     optional symbol/comment trailer decode cleanly.
  2. Zero latches and zero AIGER properties (combinational circuit only).
  3. Input count `I` and output count `O` match the truth table exactly.
  4. Every literal resolves (`structure_error`: no negative, self, forward, or
     undefined variable references).
  5. Exhaustive simulation matches every output bit of the truth table on all
     `2^n` input patterns.
  6. Count the verified graph with the same pinned ABC as development.
"""
import argparse
from importlib.util import module_from_spec, spec_from_file_location
from array import array
import json
from pathlib import Path
import re
import sys

MAX_INPUTS = 16
MASK_MEMORY_BUDGET = 2 * 1024**3

_UNSIGNED = rb"(0|[1-9][0-9]*)"
_HEADER = re.compile(rb"aig" + (rb" " + _UNSIGNED) * 5 + (rb"(?: " + _UNSIGNED + rb"){0,4}"))
_SYMBOL = re.compile(rb"([io])" + _UNSIGNED + rb" ([ -~]*)")


def read_aig(path):
    raw = Path(path).read_bytes()
    if not raw.startswith(b"aig"):
        raise ValueError("expected binary AIGER (aig)")
    newline = raw.find(b"\n")
    if newline < 0 or not _HEADER.fullmatch(raw[:newline]):
        raise ValueError("invalid binary AIGER header")
    M, I, L, O, A, *properties = map(int, raw[4:newline].split(b" "))
    if M != I + L + A:
        raise ValueError("binary AIGER maximum variable index must equal I + L + A")
    if L:
        raise ValueError(f"AIG has {L} latches; the task is combinational")
    if any(properties):
        raise ValueError("AIGER properties are outside the output format")
    pos = newline + 1
    outs = []
    for _ in range(O):
        end = raw.find(b"\n", pos)
        if end < 0 or not re.fullmatch(_UNSIGNED, raw[pos:end]):
            raise ValueError(f"expected an output literal followed by a newline at byte {pos}")
        outs.append(int(raw[pos:end]))
        pos = end + 1

    shift_limit = max(1, (2 * M).bit_length()) + 7

    def delta(p):
        value = shift = 0
        while p < len(raw):
            byte = raw[p]
            value |= (byte & 127) << shift
            p += 1
            if byte < 128:
                if shift and not byte:
                    raise ValueError("non-minimal binary AND delta")
                return value, p
            shift += 7
            if shift >= shift_limit:
                raise ValueError("binary AND delta exceeds the graph range")
        raise ValueError("truncated binary AND delta")

    ands = []
    for node in range(I + 1, M + 1):
        d0, pos = delta(pos)
        d1, pos = delta(pos)
        rhs0 = 2 * node - d0
        ands.append((rhs0, rhs0 - d1))
    _check_trailer(raw, pos, I, O)
    header = f"aig {M} {I} 0 {O} {A}\n".encode("ascii")
    return dict(I=I, L=L, O=O, A=A, outs=outs, ands=ands, latches=[],
                graph=header + raw[newline + 1:pos])


def _check_trailer(raw, pos, inputs, outputs):
    sizes = {b"i": inputs, b"o": outputs}
    seen = set()
    while pos < len(raw):
        if raw[pos] == ord("c"):
            return
        end = raw.find(b"\n", pos)
        match = _SYMBOL.fullmatch(raw[pos:end]) if end != -1 else None
        if not match:
            raise ValueError(f"invalid AIGER symbol or comment at byte {pos}")
        kind, index = match[1], int(match[2])
        key = (kind, index)
        if index >= sizes[kind] or key in seen:
            raise ValueError("out-of-range or duplicate AIGER symbol")
        seen.add(key)
        pos = end + 1


def read_truth_rows(path):
    lines = [line for line in Path(path).read_text().split("\n") if line]
    if not lines:
        raise ValueError(f"{path}: empty truth table")
    m = len(lines[0])
    if any(len(ln) != m for ln in lines):
        raise ValueError(f"{path}: ragged truth table")
    k = m.bit_length() - 1
    if (1 << k) != m:
        raise ValueError(f"{path}: {m} chars per row is not a power of two")
    if k > MAX_INPUTS:
        raise ValueError(f"{path}: {k} inputs exceeds the {MAX_INPUTS}-input limit")
    for row in lines:
        if set(row) - {"0", "1"}:
            raise ValueError(f"{path}: non-Boolean truth-table character")
    return k, lines


def truth_masks(path):
    """IWLS truth table -> (n_inputs, [output mask]).

    Character i of a row corresponds to input pattern (2^n - 1 - i), where bit
    j of pattern p is input j. Verified across all 100/100 IWLS 2023 XAIG winning
    AIG submissions.
    """
    k, lines = read_truth_rows(path)
    return k, [int(row, 2) for row in lines]


def simulate(aig, n_in):
    total = 1 << n_in
    ands = aig["ands"]
    first_gate = n_in + 1
    end = first_gate + len(ands)
    last_use = array("I", [0]) * end
    for literal in aig["outs"]:
        last_use[literal >> 1] = end
    for index in range(len(ands) - 1, -1, -1):
        gate = index + first_gate
        if last_use[gate]:
            for literal in ands[index]:
                variable = literal >> 1
                if not last_use[variable]:
                    last_use[variable] = gate

    live = sum(bool(last_use[i]) for i in range(1, first_gate))
    peak = live
    for gate in range(first_gate, end):
        if last_use[gate]:
            live += 1
            peak = max(peak, live)
            operands = {literal >> 1 for literal in ands[gate - first_gate]}
            live -= sum(bool(node) and last_use[node] == gate for node in operands)
    payload = max(0, MASK_MEMORY_BUDGET // max(1, peak) - sys.getsizeof(0))
    max_bits = max(1, payload // sys.int_info.sizeof_digit * sys.int_info.bits_per_digit)
    width = min(total, 1 << (max_bits.bit_length() - 1))
    full = (1 << width) - 1
    inputs = []
    for i in range(n_in):
        step = 1 << i
        if step >= width:
            break
        pattern = ((1 << step) - 1) << step
        span = 2 * step
        while span < width:
            pattern |= pattern << span
            span *= 2
        inputs.append(pattern)

    results = [0] * len(aig["outs"])
    for start in range(0, total, width):
        values = [None] * end
        values[0] = 0
        for i in range(n_in):
            values[i + 1] = inputs[i] if i < len(inputs) else full if start & (1 << i) else 0

        def literal_value(literal):
            value = values[literal >> 1]
            return value if literal % 2 == 0 else value ^ full

        for gate, (left, right) in enumerate(ands, first_gate):
            if last_use[gate]:
                values[gate] = literal_value(left) & literal_value(right)
                for operand in (left >> 1, right >> 1):
                    if operand and last_use[operand] == gate:
                        values[operand] = None
        for i, literal in enumerate(aig["outs"]):
            results[i] |= literal_value(literal) << start
    return results


def structure_error(aig):
    I, L = aig["I"], aig["L"]
    first_and = I + L + 1
    last_and = first_and + len(aig["ands"]) - 1
    for k, (r0, r1) in enumerate(aig["ands"]):
        own = first_and + k
        for side, lit in (("rhs0", r0), ("rhs1", r1)):
            var = lit >> 1
            if lit < 0:
                return f"malformed AIGER: AND {k} {side} is negative literal {lit}"
            if var == own:
                return f"malformed AIGER: AND {k} {side} references AND {k} itself"
            if own < var <= last_and:
                return f"malformed AIGER: AND {k} {side} forward-references AND {var - first_and}"
            if var > last_and:
                return f"malformed AIGER: AND {k} {side} names undefined variable {var}"
    for o, lit in enumerate(aig["outs"]):
        var = lit >> 1
        if lit < 0 or var > last_and:
            return f"malformed AIGER: output {o} literal {lit} names undefined variable {var}"
    return None


def graph_cost(graph):
    source = Path(__file__).with_name("iwls_cost.py")
    if not source.is_file():
        source = Path(__file__).resolve().parents[7] / "common/iwls_cost.py"
    loader = spec_from_file_location("iwls_cost", source)
    counter = module_from_spec(loader)
    loader.loader.exec_module(counter)
    return counter.graph_cost(graph, xaig=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--truth", required=True)
    ap.add_argument("--aig", required=True)
    ap.add_argument("--result", required=True)
    a = ap.parse_args()

    def emit(**kw):
        with open(a.result, "w") as f:
            json.dump(kw, f, indent=2)
        return 0

    try:
        n_in, want = truth_masks(a.truth)
    except Exception as e:
        return emit(verdict="JUDGE_ERROR", phase="input", reason=f"cannot read truth table: {e}")

    try:
        aig = read_aig(a.aig)
    except MemoryError:
        return emit(verdict="JUDGE_ERROR", reason="insufficient memory to read AIGER")
    except Exception as e:
        return emit(verdict="REJECTED", reason=f"malformed AIGER: {e}")

    if aig["O"] != len(want):
        return emit(verdict="REJECTED",
                    reason=f"AIG has {aig['O']} outputs, the function has {len(want)}")
    if aig["I"] != n_in:
        return emit(verdict="REJECTED",
                    reason=f"AIG has {aig['I']} inputs, the function has {n_in}")

    reason = structure_error(aig)
    if reason:
        return emit(verdict="REJECTED", reason=reason)

    try:
        got = simulate(aig, n_in)
    except (KeyError, IndexError) as e:
        return emit(verdict="REJECTED",
                    reason=f"malformed AIGER: undefined variable ({e})")
    except Exception as e:
        return emit(verdict="JUDGE_ERROR", reason=f"simulation failed: {e}")

    bad = [i for i, (g, w) in enumerate(zip(got, want)) if g != w]
    if bad:
        first = bad[0]
        diff_bits = bin((got[first] ^ want[first]) & ((1 << (1 << n_in)) - 1)).count("1")
        return emit(verdict="REJECTED",
                    reason=f"not equivalent: {len(bad)} of {len(want)} outputs differ",
                    failing_outputs=bad[:16], sample=first,
                    differing_patterns=diff_bits)

    try:
        metrics = graph_cost(aig["graph"])
    except (OSError, ValueError, ImportError) as error:
        return emit(verdict="JUDGE_ERROR", phase="cost", reason=str(error))
    return emit(verdict="ACCEPTED", **metrics, raw_and_gates=aig["A"],
                patterns_checked=1 << n_in, outputs_proved=len(want))


if __name__ == "__main__":
    sys.exit(main())
