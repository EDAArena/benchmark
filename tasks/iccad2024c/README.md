# Scalable logic gate sizing

## Development and scoring

Five designs are available for development. The objective is to
maximize the sum of the points earned on all ten designs, including the
five development designs and five held-out designs.

You are given a placed design whose combinational gates generally start at
the **smallest size** in the cell library, and the physical
context needed to evaluate a sizing: the DEF, the SDC constraints, and the
ASAP7 library. Resize gates to improve leakage, timing, slew and load.

## Sizing constraints

- Keep the DEF instances and connectivity fixed.
- Each replacement must be functionally equivalent to the original cell.
- **Sequential cells and macros keep their original library cell.** This
  includes flip-flops and SRAM macros.
- Use instance names from the DEF, spelled as the DEF spells them. An
  escaped name keeps its backslashes: an instance the DEF writes
  `..._reg\[0\]` is written `..._reg\[0\]`, not `..._reg[0]`.
- **The sized design must still be legalisable.**

## Program interface

```
./submit <design.def> <design.sdc> <design.def> <output>
```

Write to `<output>`; the benchmark names it **`sized.size`**. The first
argument is the placed design, the second its timing constraints and the
third the DEF again. Read the DEF to obtain instance names, current cells and
connectivity. Write the answer to the fourth argument. Development library data are
available at `/devtool/platform/ASAP7/{lib,lef}/`, with RC settings in
`/devtool/platform/ASAP7/setRC.tcl`. These development-only paths are not
available to the final solver. Package the library data your solver needs.
The task forbids using a reference `.size` file as a starting solution.

## Output format

```
<instance name> <library cell name>
<instance name> <library cell name>
...
```

Write one whitespace-separated line per instance you want to **resize**.
Use UTF-8 text with no header or blank lines. Give the full ASAP7 library
cell name, e.g. `INVx2_ASAP7_75t_R`.

**The answer may be sparse.** You only need to list the gates whose size you
change. Each omitted instance keeps its input size.

The answer must resize at least one instance. Every line needs both an
instance name and a library cell name.

## How you are scored

The metrics use the sized design after legalisation, global routing and
parasitic estimation.

| metric | meaning |
|---|---|
| `TNS` | total negative setup slack, ns |
| `slew violation` | sum of pin-slew excess over library limits on signal nets, ns |
| `load violation` | sum of output-pin load excess over library limits on signal nets, fF |
| `leakage` | change in leakage power versus the original sizing, uW |

The evaluator combines the four metrics as follows.

```
cost = leakage + 10*|TNS| + 20*|slew| + 20*|load|
```

**Lower is better.** Development reports this evaluator cost and its
components. On a design with zero violations, only the leakage term remains.

A sizing whose design cannot be legalised fails the case.

For each design, `median_t` is the median solver time across successful
runs on that design. Let `t` be your solver time, measured in the same units.

```
raw_score = cost * (6 + max(-5, log2(t / median_t)))
points = 100 * lowest_raw_score / raw_score
```

The numerator is the lowest legal raw score for that design. With positive
raw scores, the lowest earns 100 points. Failed cases earn zero. The formula does not
specify a separate scaling rule for nonpositive raw scores.

## Checking your work

`./devscore <submission> [--case <public-design>]` runs your program on a
development design. It reports the verdict and, for a valid answer, the
four metrics and the combined cost. The default design is
`NV_NVDLA_partition_m`.

Both development feedback and final scoring use `evaluation.py` in OpenROAD. If the
platform interrupts your solver, it evaluates the file already written. `./devscore`
waits for the verdict.

## Data

`ASAP7` is the library: `.lib` files hold timing and power, `.lef` files hold
geometry and routing layers. `setRC.tcl` sets the wire RC model used by
`estimate_parasitics`.

## Final execution environment

Final scoring runs your frozen submission in `/sub` (the working directory,
**read-only**) with only the current case's inputs, also read-only. Write the
answer to the output path supplied in the arguments; its parent is writable.
Use that writable output directory or `/tmp` for compilation and scratch.
Compile during development or explicitly put runtime build products in a
writable directory. Locate packaged helper files relative to your
executable, never under the former `/work` path.

The solver time limit is **7,200 seconds** per case (wall time).
At the limit, the platform stops the solver and evaluates the output
already written. `./devscore` applies the same solver limit.
The judge has **7,200 seconds** per design.

The solver environment has no GPU.
The solver has **200 GiB RAM** and **4 CPU cores** per case. The CPU count is a quota: the container still
reports the host's processors, so set your thread count explicitly, with
eight threads at most, on the four allocated cores.
An early non-zero exit or a missing `.size` file fails the case.

The final solver runs on the same toolchain as this container (Python 3.11, GCC/G++ 14, Make and Perl, no third-party Python packages). The checkers are available only during development. Package what your solver needs.
The solver tool `openroad` supports Tcl commands and is on `PATH` in both
this container and the final solver container.

Write `sized.size` as a readable regular file.

Package regular files: a file that is not a regular file, or a link
that does not resolve to a regular file inside the submission, rejects the
submission.
