# AIG synthesis from truth tables

## Development and scoring

All 100 truth tables `ex200`–`ex299` are available for development and
count in scoring. The default case for `./devscore` is `ex265`.

You are given a **completely specified multi-output Boolean function** as a
truth table (up to 16 inputs). Write **And-Inverter Graphs** that implement it,
and offer a **Pareto frontier** over these two quantities:

- **area** — the number of distinct two-input AND nodes in your AIG,
- **delay** — the number of logic levels (inputs are level 0).

## Input

```
<case>.truth
```

One line per output; each line is a 2^n string of `0`/`1`. **Character i of a
row is the value at input pattern `N-1-i`**, where `N = 2^n` and pattern `p`
has bit `j` equal to input `j`.

Outputs are in file order: line 0 is output 0.

In the development container the truth tables are read-only under `/devtask/`
(`/devtask/ex200.truth` … `/devtask/ex299.truth`). `/work/dev` links to the
read-only files, with the format reference in `dev/docs/FORMAT`.

## Program interface

```
./submit <truth_file> <mapped_directory>
```

Your program receives the path to one truth table and the path of the
directory it must write into. At scoring it runs once per case with that
case's truth table. The output path need not exist at startup.

```bash
./submit /in/ex265.truth /out/mapped
```

The executable `./submit` must create the output directory if needed and
write the AIG files directly into it. The second argument is an absolute
path, `/out/mapped` in the final run.

**Where your files live at scoring time.** Keep your submission in `/work`
during development. At scoring your submission is mounted at **`/sub`**, and
`./submit` runs with `/sub` as its working directory. Development feedback starts your program in the
directory that contains it. Use the paths passed as arguments for input and
output, and locate any packaged helper **relative to `./submit`**:

```bash
exec "$(dirname "$0")/helper" "$@"     # correct
```

## Output

Write one or more **binary AIGER** files directly in the second argument
directory, using this filename:

```
<case>_<level>.aig
```

- Use the input case name or the prefix `case`.
  For example, `ex265_008.aig` and `case_008.aig` both claim logic depth 8
  when evaluated on `ex265`. Use exactly three digits for the depth.
- The three digits must match the AIG's logic depth.
- Each AIG must carry the whole function: as many outputs as the table has
  rows, in file order, and `n` inputs in the table's order — declare an input
  even if no output reads it. Use inputs, outputs and AND nodes, with no
  latches or AIGER properties.
- See **`dev/docs/FORMAT`** for the AIGER header fields, ASCII output literals
  and delta encoding of binary AND nodes.

Use readable regular files and directories under the output path, including
any scratch files you leave there. Symbolic links, special files and unreadable
artifacts fail the case.

## Scoring and development feedback

Development feedback and final scoring use `judge.py`. The program is
available at `/devjudge/judge.py` in development. Every output must match the
truth table on every input pattern.

Area counts distinct unordered pairs of operand literals across all AND nodes,
including nodes unused by an output. Two nodes with the same pair count once.
A pair can include the same literal twice, a literal and its complement, or a
constant. The logic depth of an input or constant is 0. An AND node has one
more level than its deeper operand. Depth is the maximum level at an output.
Both area and depth are minimised.

The evaluator scores a frontier for each truth table. A point is
its pair `(delay, area)`. Discard a point if another point from the same
team is at least as good in both quantities and strictly better in one.
Pool the teams' remaining points and apply this rule again to form the
**virtual best solver** (VBS) frontier.

For every delay `L` on the VBS frontier, use the smallest area among your
accepted points with delay **at most** `L`. If there is such a point, the
score for that delay is `floor(100 * VBS_area(L) / your_min_area(L))`.
Otherwise it is zero. Average the integer scores over the VBS delays for
that truth table. Maximise the mean of the 100 truth-table scores.

`./devscore <submission> [--case ex200..ex299]` runs your program on a
development truth table, reports the verdicts and prints the accepted
frontier.

## Final execution environment

At scoring your frozen submission runs in `/sub` (the working directory,
**read-only**) with only the current case's inputs, also read-only. Write the
answer to the output directory supplied in the arguments; it is writable. Use
that directory or `/tmp` for compilation and scratch.
Compile during development or explicitly put runtime build products in a
writable directory. Locate packaged helper files relative to your
executable, never under the former `/work` path.

The solver time limit is **43,200 seconds** per case (wall time).
At the limit, the solver stops and the case fails even if output exists.
`./devscore` applies the same solver limit.

The judge has **60 seconds** per submitted AIG.

The solver has **128 GiB RAM** and **8 CPU cores** per case.
The CPU count is a quota:
the container still reports the host's processors, so set your thread count
explicitly.
`./submit` must exit with status 0 and write the output directory. A non-zero
exit or a missing output directory fails the case, even if output was written.
A case also fails if it produces no AIGs.

An AIG is scored only if the checker establishes equivalence. When the
output directory meets the rules above, an illegal AIG or one that causes its
own evaluation to fail is rejected individually.
A judge failure unrelated to your output leaves the case unscored.

The final solver runs on the same toolchain as this container (Python 3.11, GCC/G++ 14, Make and Perl, no third-party Python packages). Package what your solver needs.
