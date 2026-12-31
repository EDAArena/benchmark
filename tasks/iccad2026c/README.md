# SoC floorplanning

## Development and scoring

Use the case files mounted under `/devtask` to develop.

You are given a set of rectangular blocks. Each block has a target area and
some of them carry structural constraints. Choose a position and a shape for
every block while satisfying every hard constraint.

A hard-constraint violation makes a layout infeasible. Minimize the cost below. The
task prohibits reverse-engineering the dataset
generator.

## Program interface

```
./submit <case.json> <output>
```

The case file is JSON. Its fields:

| Field | Shape | Meaning |
|---|---|---|
| `block_count` | int `n` | how many blocks there are |
| `area_targets` | `[n]` | target area of each block |
| `b2b_connectivity` | `[e][3]` | `(i, j, weight)` block-to-block nets |
| `p2b_connectivity` | `[e][3]` | `(pin, i, weight)` pin-to-block nets |
| `pins_pos` | `[p][2]` | `(x, y)` of each external pin |
| `constraints` | `[n][5]` | `(fixed, preplaced, mib, cluster, boundary)` |
| `target_positions` | `[n][4]` | `(x, y, w, h)`; `-1` where free |

Block and pin indices are 0-based.

Write one line per block to `<output>`:

```
x y width height
```

in block-index order. Separate the values with whitespace or commas. Ignore
text from `#` to the end of its line. Each nonblank line must then contain
exactly four values. `(x, y)` is the lower-left corner. The
block covers `[x, x + width] × [y, y + height]`.

Write `floorplan.txt` as a readable regular file at the supplied output path.
**Write exactly `block_count` records. All four values must be finite, and
width and height must both be positive.** The upper-right coordinates
`x + width` and `y + height` must be finite and strictly greater than `x`
and `y`, respectively, in floating point.

## Input details

- `constraints[i] = (fixed, preplaced, mib_id, cluster_id, boundary_code)`.
  - `fixed` — the block keeps the dimensions in `target_positions[i]`. The
    position is still yours to choose.
  - `preplaced` — the block keeps the position and dimensions in
    `target_positions[i]`.
  - `mib_id` — blocks sharing a nonzero id should have identical `(w, h)`
    rounded to four decimal places. This is a soft constraint.
  - `cluster_id` — blocks sharing a nonzero id should form one connected
    region. A shared edge segment of positive length or a permitted overlap
    connects blocks. Corner-only contact leaves them separate. This is a soft
    constraint.
  - `boundary_code` — a bitmask with `1` for left, `2` for right, `4` for top
    and `8` for bottom of your layout's own bounding box. Corners are sums
    (`5` = top-left, `10` = bottom-right). For each required side, the gap
    must be less than `1e-6` to count as touching. This is a soft constraint.
- The arrays have no padding. A `-1` in `target_positions` marks a free
  coordinate or dimension.

## Hard constraints

A violation makes the case `INVALID`.

1. **No two blocks overlap.** Touching edges is allowed. A pair overlaps if
   its rectangles intersect by more than `1e-6` along both axes.
2. **Area tolerance.** A block without `fixed` or `preplaced` must have
   `w * h` within **1%** of its target area. The relative error is computed
   in floating point.
3. **Fixed-shape blocks** must keep each of `w` and `h` within `1e-4` of its
   specified value.
4. **Preplaced blocks** must keep each of `x`, `y`, `w` and `h` within
   `1e-4` of its specified value.

## Scoring and development feedback

A valid layout is measured on three metrics. Lower is better for each.

- **Weighted wirelength (HPWL).** For every `b2b_connectivity` row
  `(i, j, weight)`: `weight` times the Manhattan distance between the centres
  of blocks `i` and `j`. For every `p2b_connectivity` row `(pin, i, weight)`:
  `weight` times the Manhattan distance between the pin and the centre of
  block `i`. A block's centre is `(x + width/2, y + height/2)`. Every row
  counts; a row that is the reverse of another row counts again.
- **Bounding-box area.** `(max(x + width) - min(x)) * (max(y + height) - min(y))`
  over all blocks.
- **Soft-constraint violation rate.** A boundary-constrained block contributes
  one violation if it misses one or more required sides. Each grouping
  contributes its number of connected components minus one. Each MIB group
  contributes its number of distinct shapes minus
  one. Normalize their sum by the number of boundary-constrained blocks plus
  the sum of (group size minus one) over the grouping and MIB groups. A layout
  with no soft constraints has a zero violation rate.

Each of the three metrics must be a finite, non-negative number for the
layout to be valid.

For wirelength and bounding-box area, define each gap relative to the
corresponding reference baseline for that design. Let `V_rel` be the
soft-constraint violation rate and `R` the ratio of solver time to the
median solver time across teams on that design.

```
gap(x) = max(0, (x - baseline_x) / baseline_x)
quality = (1 + 0.5 * (gap(HPWL) + gap(area))) * exp(2 * V_rel)
feasible_cost = min(10 - 1e-6, quality * max(0.7, R^0.3))
```

An infeasible layout costs 10. Minimize the weighted mean of the final
case costs. Weights are proportional to `exp(n / 12)` for `n` blocks
and normalized over the 80 held-out designs.

The validation set has one design per size from 21 to 120 blocks.
In each group of five consecutive sizes, the smallest is available
for development and the other four count toward the final score.
This gives 20 development designs and 80 held-out designs.
We measure HPWL, bounding-box area, soft violations and the elapsed
time of the full `./submit` call. The reference test-set baselines
are unavailable here.

Development and final scoring use the same layout evaluator.
`./devscore <submission> [--case <case>]` reports feasibility, HPWL,
bounding-box area and violation counts. With no option it runs `n021` and
`n071`. Use `--case` to select any case with a JSON file under `/devtask`.
Each run starts in the submission's directory. The
command exits 2 for an invalid invocation or when no development verdict is
available for a selected case. Otherwise it exits 0 if all selected layouts
are valid, or 1 if a layout is invalid, the required output is missing, or
your program exits unsuccessfully. `./devscore` waits for the verdict.

## Final execution environment

The judge runs your frozen submission in `/sub` (the working directory,
**read-only**) with only the current case's inputs, also read-only. Write the
answer to the output path supplied in the arguments; its parent is writable.
Use that writable output directory or `/tmp` for compilation and scratch.
Compile during development or explicitly put runtime build products in a
writable directory. Locate packaged helper files relative to your executable.

The solver time limit is **43,200 seconds** per case (wall time).
At the limit, the solver stops and the case fails even if output exists.
`./devscore` applies the same solver limit.

The solver has **250 GiB RAM**
and **48 CPU cores** per case.
The CPU count is a quota: the container still reports the host's processors,
so set your thread count explicitly. `./submit` must exit with status 0 and write the output file. A non-zero exit or a missing output file fails the case, even if the output file was written.
The final toolchain includes Python 3.11 with its standard library, GCC/G++ 14,
Make and Perl. Package any extra dependencies your solver needs.
