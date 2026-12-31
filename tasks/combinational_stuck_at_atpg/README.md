# Combinational single stuck-at ATPG

## Development

The development circuit is `ctrl`. Final evaluation uses five other circuits.

You are given a **gate-level combinational circuit** and a fault model. Produce
a set of input vectors that detects as many single stuck-at faults as possible,
using as few vectors as possible.

Keep the input netlist fixed. The submitted file specifies the input vectors.

## What you are given

`dev/ctrl.v` is a gate-level netlist: `module top` with escaped port names,
`input`, `output` and `wire` declarations, and a flat list of `assign` expressions over
`&`, `|` and `~` only. An output may be tied to a constant (`1'b0` or `1'b1`).
Every circuit in this task is written in this form.

The circuit is **combinational**: there is no state, no clock, and no feedback.
A vector is therefore a complete description of the circuit's inputs at one
instant, and its outputs are a pure function of it.

## The fault model

**Single stuck-at, pin-level, uncollapsed.**

- Every *pin* of every gate is a fault site: each input pin `A1, A2, ...` and
  the output pin `Y`. Primary inputs and primary outputs are sites too.
- Count two faults per site, stuck at `0` (`sa0`) and stuck at `1` (`sa1`).
  Consider one fault at a time. A fault on a gate input affects only that pin.
  A gate output fault or a primary input fault affects all uses of its signal.
  A primary output fault affects only the observed output.
- **Faults are never collapsed.** Two faults that happen to have identical
  behaviour are still two faults, and both count.
- A fault is **detected** by a vector when at least one primary output
  differs from its fault-free value under the same vector.

**What counts as a gate.** Use these rules for each `assign`.

- every operator makes one gate with as many inputs as it has operands
  (`a & b & c` is one three-input gate, not a chain of two-input gates);
  `~` binds tightest, then `&`, then `|`;
- every negated operand `~x` is a one-input `not` gate of its own;
- `assign y = x;`, `assign y = ~x;` and `assign y = 1'b0;` are gates too
  (`buf` or `not`), with an input pin and an output pin.

So `assign n = ~a & b;` is two gates with five pins, ten faults: the `and`
gate (`A1`, `A2`, `Y`) and the inverter (`A1`, `Y`).

Fault coverage is `detected / faults_total`. A fault counts once toward
`detected` if any of your vectors detects it. `faults_total` includes every
fault in the circuit, including faults that no vector can detect.

The development circuit `ctrl` has **2,054** faults: 14 on its 7 primary
inputs, 1,988 on the pins of its 410 gates (the `~` terms add 235 inverters to
its 175 `assign` lines), and 52 on its 26 primary outputs.

## What to produce

`./submit <netlist> <output_path>` writes a readable, regular UTF-8 text file without
a byte-order mark to `<output_path>`. The path names the file itself; its
directory already exists. Here are two vectors for `ctrl`.

```
pi_list \opcode[0] \opcode[1] \opcode[2] \opcode[3] \opcode[4] \op_ext[0] \op_ext[1]
0111010
1110001
```

- Write one header before the vectors. Start the line with `pi_list` in
  lowercase, then give the whitespace-separated primary input names **in
  the order the netlist declares them**.
- Write at least one vector, one per line. Each vector has exactly one
  `0` or `1` per primary input, with no separators or padding.
- Each repetition of a vector counts toward `vectors`.
- You may include blank lines and comment lines that begin with `#`.

## How you are scored

For this combinational task, maximize fault coverage on each circuit.
At equal coverage, fewer vectors rank higher.

| quantity | direction | meaning |
|---|---|---|
| `fc` | higher is better | fraction of the fault list your vectors detect |
| `vectors` | lower is better | how many vectors you emitted |

A missing or invalid output or a solver failure invalidates the case.
The solver time `solver_s` is recorded separately.

## What the development feedback shows

`./devscore ./submit` runs your submission on `ctrl` and reports a verdict.
For a valid file it prints `fc`, `vectors`, `solver_s` and the fault count.
Development and final scoring run the same `judge.py`. In development it is
at `/devjudge/judge.py`, alongside `judge_core.py`. The fault list
`/devjudge/fault_lists/ctrl.faults` has two rows per site, one for each stuck value.

`./devscore` runs in the development environment. Use `./smoke-submit .` to check the final launch on a development input.

## Final execution environment

The judge runs your frozen submission in `/sub` (the working directory,
**read-only**) with only the current case's inputs, also read-only. Write the
answer to the output path supplied in the arguments; its parent is writable.
Use that writable output directory or `/tmp` for compilation and scratch.
Compile during development or explicitly put
runtime build products in a writable directory. Locate packaged helper files
relative to your executable, never under the former `/work` path.

The solver time limit is **43,200 seconds** per case (wall time).
At the limit, the solver stops and the case fails even if output exists.
`./devscore` applies the same solver limit.

The solver has **128 GiB RAM** and **32 CPU cores** per case.
The CPU count is
a quota: the container still reports the host's processors, so set your thread count
explicitly.
`./submit` must exit with status 0 and write the output file. A non-zero
exit or a missing output file fails the case, even if the output file was
written.
An evaluation failure caused by your output
fails that case as `INVALID`. An evaluation failure unrelated to your output
leaves the case unscored.
The solver environment provides Python 3.11 (standard library), GCC/G++ 14,
Make and Perl. Package all other required dependencies with the submission.
The checkers in `/devjudge` are available only during development.
