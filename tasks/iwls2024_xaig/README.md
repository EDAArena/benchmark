# Minimum-size XAIG synthesis from truth tables

## Development and scoring

Develop with the 100 public truth tables `ex00`–`ex99`; final scoring evaluates
your submission on all 100 cases. `./devscore <submission> [--case ex00..ex99]`
defaults to `ex00`.

You are given a **completely specified multi-output Boolean function** as a
truth table (up to 16 primary inputs). Synthesize a functionally equivalent
**XOR-And-Inverter Graph (XAIG)** encoded in binary AIGER format with the **smallest
possible number of two-input AND and XOR gates (`xaig_nodes`)**. **Lower is better.**

Binary AIGER represents XOR with AND nodes and complemented edges.
The cost uses the XORs recognised by ABC as specified below.

## Input

```
<case>.truth
```

One line per output; each line is a $2^n$-character string of `0` and `1`.
**Character `i` of a row is the value at input pattern `N - 1 - i`**, where
`N = 2^n` and pattern `p` has bit `j` equal to input `j` (`0 <= j < n`).

Outputs appear in file order: line 0 is output 0.

In the development container the truth tables are mounted read-only under
`/devtask/` (`/devtask/ex00.truth` … `/devtask/ex99.truth`), and `/work/dev/`
links to the same read-only files.

## Program interface

```
./submit <truth_file> <output_aig>
```

The executable `./submit` receives one input path and one output path.
Write a single binary AIGER file at the output path.

## Output

Write one **binary AIGER (`aig`)** file as a readable regular file at
`<output_aig>`:

- Header: `aig M I L O A` followed by LF (`\n`), where `L == 0` (combinational
  only), `I == n` (exact input count, even if an input is unused),
  `O == num_outputs` (exact output count in file order), `A >= 0`, and
  `M == I + A`. No AIGER properties are permitted.
- Output literals: `O` lines, each an unsigned integer literal (`2 * var` for
  positive, `2 * var + 1` for inverted; `0` = constant 0, `1` = constant 1;
  input `j` has variable `j + 1`, literals `2*(j+1)` / `2*(j+1)+1`).
- Binary AND gates: for each gate variable `g = I + 1 .. I + A` (literal
  `2 * g`), two unsigned LEB128 deltas `d0`, `d1` encoding `rhs0 = 2 * g - d0`
  and `rhs1 = rhs0 - d1` with `0 <= rhs1 <= rhs0 < 2 * g`.
- Optional AIGER symbol table (`i`/`o` lines) and comment section (`c`).

## Scoring and development feedback

Development feedback and final scoring use `judge.py` and the same ABC
build. Every output must match the truth table on all $2^n$ input patterns.
For an equivalent circuit, ABC runs `&read circuit.aig; &st -m -L 1; &ps -m`.
The cost `xaig_nodes` is its node count (two-input ANDs plus recognized XORs).

For each truth table, let `best` be the smallest `xaig_nodes` among all
correct XAIG entries on that table. A correct result earns
`100 * best / xaig_nodes` points. An incorrect or missing circuit earns zero.
Maximise the sum over the 100 tables for XAIG synthesis.

`./devscore <submission> [--case ex00..ex99]` runs your solver on a truth table
and prints the equivalence verdict, `xaig_nodes`, and logic depth.

## Final execution environment

At scoring your frozen submission runs in `/sub` (the working directory,
**read-only**) with only the current case's truth table, also read-only. Write
the answer as a readable regular file at the output path supplied in the
arguments; its parent is writable. Use that directory or `/tmp` for compilation
and scratch. Compile during development or explicitly put runtime build
products in a writable directory. Locate packaged helper files relative to your
executable, never under the former `/work` path.

The solver time limit is **43,200 seconds** per case (wall time).
At the limit, the solver stops and the case fails even if output exists.
`./devscore` applies the same solver limit.

The judge has **60 seconds** per submitted AIG.

The solver has **128 GiB RAM** and **8 CPU cores** per case.
The CPU count is a quota: the container still reports the
host's processors, so set your thread count explicitly. `./submit` must exit
with status 0 and write `<output_aig>`. A non-zero exit or a missing output
file fails the case, even if output was written.

An AIG is rejected if the checker cannot establish equivalence. An evaluation
failure caused by your output fails that case as `INVALID`. An evaluation
failure unrelated to your output leaves the case unscored.

The final solver runs on the same toolchain as this container (Python 3.11, GCC/G++ 14, Make and Perl, no third-party Python packages). Package what your solver needs.
