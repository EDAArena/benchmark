#!/usr/bin/env python3
"""IWLS 2026 logic-synthesis judge -- structural + exhaustive simulation.

This judge replaces ABC.  It does NOT delegate the proof to a tool: for a
*completely specified* multi-output Boolean function with at most 16 inputs,
exhaustive simulation of all 2^n input patterns is not a sample, it is a
proof.  Every input combination is evaluated on the submitted AIG and compared
against the reference truth table.

Why not ABC: the contest's own scorer uses

    abc -c "read_truth -xf <truth>; st; &get; &cec -t <aig>"

and the ABC 1.01 build available here (April 2024) *crashes* on exactly the
truth tables that contain a constant output -- 23 of the 100 benchmarks.
That is a defect of the tool, not of the task; the judge therefore decodes
AIGER itself (following aiger.c from AIGER 1.9.9) and simulates.

Checks, in order (structural checks precede the proof, because a malformed
file is not worth 65,536 simulations):

  1. the file is binary AIGER (`aig`) and decodes cleanly,
  2. no latches (the contest is combinational),
  3. output count equals the function's output count and input count its
     input count -- an input the function never reads is still declared,
  4. every literal resolves (`structure_error`): no undefined variable, no
     forward or self reference, no negative literal,
  5. exhaustive simulation equals the truth table on every pattern,
  6. area = number of AND nodes; delay = logic levels (inputs = level 0).

Verdicts: ACCEPTED / REJECTED (the submission is at fault, a malformed file
included), TIMEOUT, JUDGE_ERROR (the harness could not decide, for example
because it ran out of memory -- never used to blame the submission).
"""
import argparse
from array import array
import json
from pathlib import Path
import re
import sys

MAX_INPUTS = 16          # 2^16 patterns is 65,536; beyond that we do not simulate
MASK_MEMORY_BUDGET = 2 * 1024**3  # bound the exhaustive simulation working set


_UNSIGNED = rb"(0|[1-9][0-9]*)"
_HEADER = re.compile(rb"aig" + (rb" " + _UNSIGNED) * 5 + (rb"(?: " + _UNSIGNED + rb"){0,4}"))
_SYMBOL = re.compile(rb"([io])" + _UNSIGNED + rb" ([ -~]*)")


def read_aig(path):
    raw = Path(path).read_bytes()
    if not raw.startswith(b"aig"):
        raise ValueError("expected binary AIGER (aig)")
    newline = raw.find(b'\n')
    if newline < 0 or not _HEADER.fullmatch(raw[:newline]):
        raise ValueError("invalid binary AIGER header")
    M, I, L, O, A, *properties = map(int, raw[4:newline].split(b' '))
    if M != I + L + A:
        raise ValueError("binary AIGER maximum variable index must equal I + L + A")
    if L:
        raise ValueError(f"AIG has {L} latches. The task is combinational")
    if any(properties):
        raise ValueError("AIGER properties are outside the output format")
    pos = newline + 1
    outs = []
    for _ in range(O):
        end = raw.find(b'\n', pos)
        if end < 0 or not re.fullmatch(_UNSIGNED, raw[pos:end]):
            raise ValueError(f"expected an output literal followed by a newline at byte {pos}")
        outs.append(int(raw[pos:end]))
        pos = end + 1

    # Deltas can only name variables in this graph. Bound the work on an
    # unterminated delta without putting a separate limit on the graph size.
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
    return dict(I=I, L=L, O=O, A=A, outs=outs, ands=ands, latches=[])


def _check_trailer(raw, pos, inputs, outputs):
    """Permit optional symbols and comments without using them to map ports."""
    sizes = {b"i": inputs, b"o": outputs}
    seen = set()
    while pos < len(raw):
        # ABC-written contest files also use a bare 'c' or attach binary
        # metadata immediately after it. The graph ends at this marker.
        if raw[pos] == ord("c"):
            return
        end = raw.find(b"\n", pos)
        match = _SYMBOL.fullmatch(raw[pos:end]) if end != -1 else None
        if not match:
            raise ValueError(f"invalid AIGER symbol or comment at byte {pos}")
        kind, index = match[1], int(match[2])
        key = kind, index
        if index >= sizes[kind] or key in seen:
            raise ValueError("out-of-range or duplicate AIGER symbol")
        seen.add(key)
        pos = end + 1


def read_truth_rows(path):
    """Read and validate the case's Boolean truth table."""
    lines = [line for line in Path(path).read_text().split('\n') if line]
    if not lines:
        raise ValueError(f"{path}: empty truth table")
    m = len(lines[0])
    if any(len(l) != m for l in lines):
        raise ValueError(f"{path}: ragged truth table")
    k = m.bit_length() - 1
    if (1 << k) != m:
        raise ValueError(f"{path}: {m} chars per row is not a power of two")
    if k > MAX_INPUTS:
        raise ValueError(f"{path}: {k} inputs exceeds the {MAX_INPUTS}-input "
                         f"exhaustive-simulation limit")
    for row in lines:
        if set(row) - {'0', '1'}:
            raise ValueError(f"{path}: non-Boolean truth-table character")
    return k, lines


def truth_masks(path):
    """IWLS truth table -> (n_inputs, [output mask]).

    The convention is measured, not assumed: for a case's truth table against
    the contest's own AIG of that case, character i of a row corresponds
    to input pattern N-1-i (N = 2**n_inputs).  With the natural order no
    output matched; with the reversed order all did.
    """
    k, lines = read_truth_rows(path)
    m = 1 << k
    masks = []
    for row in lines:
        v = 0
        for idx, ch in enumerate(row):
            if ch == '1':
                v |= 1 << (m - 1 - idx)
        masks.append(v)
    return k, masks


def simulate(aig, n_in):
    """Exhaustive simulation with bounded pattern batches and last-use release."""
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

    # Count the live values at their fanout frontier. For a wide graph the
    # pattern window shrinks; every input assignment is still evaluated.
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
    """Why the graph cannot be evaluated, or None when every literal resolves.

    A literal may name the constant, an input, a latch, or an AND that is
    defined before it is used; the ANDs are evaluated in file order.  Anything
    else is a defect of the submitted file, which the AIGER report calls not
    well formed: a variable the file never defines, a forward or self
    reference, a binary delta corrupted into a negative literal.  Such a file
    is a rejection of the file.  It is not a harness failure, which is what
    the simulator's `KeyError` used to be reported as.
    """
    I, L = aig["I"], aig["L"]
    first_and = I + L + 1                    # variable index of AND 0
    last_and = first_and + len(aig["ands"]) - 1
    for k, (r0, r1) in enumerate(aig["ands"]):
        own = first_and + k                  # an operand must be defined before this AND
        for side, lit in (("rhs0", r0), ("rhs1", r1)):
            var = lit >> 1
            if lit < 0:
                return f"malformed AIGER: AND {k} {side} is the negative literal {lit}"
            if var == own:
                return (f"malformed AIGER: AND {k} {side} is literal {lit}, "
                        f"which names AND {k} itself")
            if own < var <= last_and:
                return (f"malformed AIGER: AND {k} {side} is literal {lit}, which names "
                        f"AND {var - first_and}, defined later")
            if var > last_and:
                return (f"malformed AIGER: AND {k} {side} is literal {lit}, "
                        f"which names undefined variable {var}")
    for o, lit in enumerate(aig["outs"]):
        var = lit >> 1
        if lit < 0 or var > last_and:
            return (f"malformed AIGER: output {o} is literal {lit}, "
                    f"which names undefined variable {var}")
    return None


def area_depth(aig):
    """Count unordered pairs of operand literals and levels at the outputs.

    Duplicate pairs occur in the contest's AIGs: two gates can share one
    pair, so that the area is smaller than the number of gates. Every pair
    counts, including pairs on unused gates.
    """
    inputs = aig["I"]
    n_vars = inputs + len(aig["ands"]) + 1
    levels = array("I", [0]) * n_vars
    seen_pairs = set()
    for node, (a, b) in enumerate(aig["ands"], inputs + 1):
        levels[node] = 1 + max(levels[a >> 1], levels[b >> 1])
        a, b = sorted((a, b))
        seen_pairs.add(a * (2 * n_vars) + b)
    return len(seen_pairs), max((levels[o >> 1] for o in aig["outs"]), default=0)


def submission_filename_error(path, design, depth):
    name = Path(path).name
    match = re.fullmatch(r"([A-Za-z0-9]+)_([0-9]{3})\.aig", name)
    if not match or match[1] not in (design, "case"):
        return f"expected {design}_LLL.aig or case_LLL.aig"
    claimed = int(match[2])
    if claimed != depth:
        return f"filename claims level {claimed} but the AIG has depth {depth}"
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--truth", required=True)
    ap.add_argument("--aig", required=True)
    ap.add_argument("--result", required=True)
    ap.add_argument("--design", help="Apply the benchmark's submission filename contract")
    a = ap.parse_args()

    def emit(**kw):
        with open(a.result, "w") as f:
            json.dump(kw, f, indent=2)
        return 0

    try:
        n_in, want = truth_masks(a.truth)
    except Exception as e:                      # noqa: BLE001 - harness fault
        return emit(verdict="JUDGE_ERROR", phase="input", reason=f"cannot read truth table: {e}")

    try:
        aig = read_aig(a.aig)
    except MemoryError:
        return emit(verdict="JUDGE_ERROR", reason="insufficient memory to read AIGER")
    except Exception as e:                      # noqa: BLE001 - submission fault
        return emit(verdict="REJECTED", reason=f"malformed AIGER: {e}")

    if aig["O"] != len(want):
        return emit(verdict="REJECTED",
                    reason=f"AIG has {aig['O']} outputs, the function has {len(want)}")
    if aig["I"] != n_in:
        return emit(verdict="REJECTED",
                    reason=f"AIG has {aig['I']} inputs, the function has {n_in}")
    # Note: an AIG with zero AND nodes is NOT rejected here. A pure-routing
    # AIG (outputs wired straight to inputs) is legal AIGER, and for a
    # function that is genuinely a permutation of its inputs it is a correct
    # answer with area 0. The equivalence proof decides it, as it should:
    # the checked property is the function, not the node count.

    # The proof checks the function on the declared inputs, including any
    # input that no output depends on.

    # A literal that resolves to nothing is the file's defect, not the
    # harness's: decide it before the simulator's lookup fails.
    reason = structure_error(aig)
    if reason:
        return emit(verdict="REJECTED", reason=reason)

    try:
        got = simulate(aig, n_in)
    except (KeyError, IndexError) as e:         # submission fault; structure_error lets none through
        return emit(verdict="REJECTED",
                    reason=f"malformed AIGER: a literal names no defined variable ({e})")
    except Exception as e:                      # noqa: BLE001 - harness fault, for example out of memory
        return emit(verdict="JUDGE_ERROR", reason=f"simulation failed: {e}")

    bad = [i for i, (g, w) in enumerate(zip(got, want)) if g != w]
    area, depth = area_depth(aig)
    if bad:
        first = bad[0]
        diff_bits = bin((got[first] ^ want[first]) & ((1 << (1 << n_in)) - 1)).count("1")
        return emit(verdict="REJECTED",
                    reason=f"not equivalent: {len(bad)} of {len(want)} outputs "
                           f"differ under at least one input pattern",
                    failing_outputs=bad, sample=first,
                    differing_patterns=diff_bits,
                    area=area, depth=depth)
    if a.design:
        reason = submission_filename_error(a.aig, a.design, depth)
        if reason:
            return emit(verdict="REJECTED", reason=reason, area=area, depth=depth)
    return emit(verdict="ACCEPTED", area=area, depth=depth,
                patterns_checked=1 << n_in, outputs_proved=len(want))


if __name__ == "__main__":
    sys.exit(main())
