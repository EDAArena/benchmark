# Timing fixing by useful skew

## Development and scoring

Develop on `testcase0`–`testcase4`. Given a clock tree, a buffer library
and the path delays for two timing corners, improve setup and hold WNS/TNS
while minimising clock-buffer area.

## Clock-tree constraints

The clock tree is restricted to buffer insertion and resizing. Every
buffer type must come from `buf.lib`. Its delay depends on its fanout.

- Keep `ROOT_CLK` and every original buffer and flip-flop by name. Keep
  the original flip-flops as `FIFO` leaves, with exactly the same flip-flop
  names and count.
- Keep the ancestor/descendant relation between all original nodes. If you
  remove the inserted buffers and reconnect their children to their drivers,
  every original node must have its original parent again. Levels can change.
- Every buffer and flip-flop must have exactly one driver. A flip-flop is a
  leaf.
- The root and every buffer must drive at least one and at most **5** children.
  Count both buffers and flip-flops.

Data-path delays and logic are fixed.

## Program interface

```
./submit <case directory> <output>
```

`<case directory>` contains the four files below. Write one nonempty regular
file to `<output>`. The benchmark names it **`modified_clk_tree.structure`**.
Use the same format as `clk_tree.structure`.

## Input

### `clk_tree.structure` -- the tree

```
Root: ROOT_CLK
	[1] BUF_0 (REALBUF_X8)
		[2] BUF_4 (REALBUF_X4)
			[3] FF_37 (FIFO) (SINK)
			[3] FF_12 (FIFO) (SINK)
		[2] BUF_81 (REALBUF_X8)
			[3] BUF_51 (REALBUF_X2)
				[4] FF_47 (FIFO) (SINK)
```

Begin with `Root: ROOT_CLK` at level zero. Write each other line in one of
these forms.

```
<indent>[<level>] <instance name> (<cell type>)      buffer
<indent>[<level>] <instance name> (FIFO) (SINK)      flip-flop
```

Write levels as positive decimal integers without leading zeros (`[1]`,
`[2]`, and so on). The most recent node at level *n − 1* is the driver of a
node at level *n*. Keep each subtree contiguous and update descendant levels
when inserting a buffer. Indent each node line with one tab per level, as in
the example. Use UTF-8 text without a byte-order mark, and separate the
fields of a line with Unicode whitespace (the `White_Space` characters, which
include spaces and tabs). Empty lines are allowed. Other lines must match
the root, buffer or flip-flop form.

Write one parenthesised cell type from `buf.lib` on a buffer line, and
`(FIFO) (SINK)` on a flip-flop line. Use distinct instance names, so each name
is one node. An instance name is a word of ASCII letters, digits and
underscores. In `BUF_0 (REALBUF_X8)`, the instance is `BUF_0` and the type is
`REALBUF_X8`. Name new buffers `NEW_BUF_0`, `NEW_BUF_1`, and so on.

### `buf.lib` -- the library

```
cell (REALBUF_X2) {
    SIZE 0.356 BY 0.356
    SS_DELAY 0.05 0.056 0.066 0.084 0.108
    FF_DELAY 0.0189 0.023 0.0292 0.039 0.05
}
```

- The product of the width and height in `SIZE` is the cell's area.
- `SS_DELAY` and `FF_DELAY` list the delay for fanout **1 through 5**.

Every case ships the same library, with five entries in every delay list.

### `SS_delay.rpt`, `FF_delay.rpt` -- the data paths

```
Clock Period : 0.3
#Path       launch DFF    ->  capture DFF      data path delay
----------------------------------------------------------------------------
Path1 :     FF_1354 ->  FF_3517    0.2461
```

The data-path delay is fixed and does not change with your edits. The two
files list the same flip-flop pairs with different delays: setup uses the
`SS_delay.rpt` delays and hold the `FF_delay.rpt` delays. All times are in
nanoseconds.

## How timing is computed

For path *i*, with `Tclk` the clock period, `Tsetup = 0.08*Tclk` and
`Thold = 0.05*Tclk`:

```
Slack_setup(i) = Tclk - Tsetup - D_data(i) + Skew
Slack_hold(i)  = D_data(i) - Thold - Skew

Skew = D_clk_capture - D_clk_launch
```

where `D_clk_x` is the **sum of the buffer delays** on the clock path from the
root to flip-flop *x*, evaluated at each buffer's actual fanout.

Each corner has its own data-path file and library column:

| corner | file | library delays | checks |
|---|---|---|---|
| **SS** slow-slow | `SS_delay.rpt` | `SS_DELAY` | **setup** |
| **FF** fast-fast | `FF_delay.rpt` | `FF_DELAY` | **hold** |

`D_clk_x` is accumulated from the flip-flop's driver up to the root, the
running total rounded to three decimal places (0.001) after each buffer. The
root contributes zero delay, so a flip-flop driven directly by the root has
zero clock latency. Each slack is rounded to four decimal places (0.0001)
before violations are counted.

## How you are scored

A path is violated if its rounded slack is negative. Each corner has its own
metrics:

- `WNS` -- worst negative slack (0 when clean, negative otherwise).
- `TNS` -- total negative slack, the sum of all negative slacks (0 when clean).
- `NVP` -- the number of violated paths.

The two area values are the clock buffer area before and after your edit.

This evaluation uses eight held-out cases. The evaluator measures the
relative change of each quantity from its value in the original tree.
For `x` equal to a corner's TNS or WNS, or to the buffer area, define
`gain(x) = 1 - x / original_x`.

```
score = alpha * (gain(TNS_SS) + gain(WNS_SS))
      + beta  * (gain(TNS_FF) + gain(WNS_FF))
      + gamma * gain(area)
```

All three coefficients are positive and sum to 1. They vary by case and
are undisclosed. Setup is most important, with
hold and area of similar importance. A clean corner has zero TNS and WNS.
`NVP` is a diagnostic.

Maximize the sum over the cases. Shorter total runtime breaks ties.
A constraint or format violation earns no credit on that case.

## Checking your work

Development feedback caches clock paths in the contest timing checker.
Final evaluation runs the original checker executable.

`./devscore <submission> [--case testcase0..testcase4]` runs your
program on a public case and prints the verdict and the metrics. It defaults
to `testcase2`. `./devscore` waits for the verdict.

Run this command for the accelerated timing and area report on a tree you wrote.

```
LC_ALL=C.UTF-8 python3 -IB /devtool/iccad2026d_fast_checker.py \
    /devtool/checker /devtool/libtcl9.0.so \
    case/clk_tree.structure out/modified_clk_tree.structure \
    case/buf.lib case/FF_delay.rpt case/SS_delay.rpt
```

The raw command can exit with status 0 when it rejects an output. Its report
is complete when the run ended normally, the final `Timing  Summary` holds
both corner rows, both area values are printed, a positive original area is
reported and no `[Error]` line appears. Use `./devscore` for the legality
verdict and the metrics, even when the raw command exits with status 0.

## Final execution environment

The judge runs your frozen submission in `/sub` (the working directory,
**read-only**) with only the current case's inputs, also read-only. Write the
answer to the output path supplied in the arguments; its parent is writable.
Use that writable output directory or `/tmp` for compilation and scratch.
Compile during development or explicitly put runtime build products in a
writable directory. Locate packaged helper files relative to your
executable, never under the former `/work` path.

The solver time limit is **600 seconds** per case (wall time).
This includes reading the input and writing the output.
At the limit, the solver stops and the case fails even if output exists.
`./devscore` applies the same solver limit.

The solver has **128 GiB RAM** and **8 CPU cores** per case. The CPU count is a quota: the container still reports the host's processors, so set your thread count explicitly. `./submit` must exit with status 0 and write the required output file. An evaluation failure caused by your output fails that case as `INVALID`. An evaluation failure unrelated to your output leaves the case unscored. The final solver runs on the same toolchain as this container (Python 3.11, GCC/G++ 14, Make and Perl, no third-party Python packages). Package what your solver needs.
