# 3D global routing

## Development and scoring

Use the eight public 3D benchmarks (`adaptec1` through `adaptec5` and
`newblue1` through `newblue3`) for development. A tiny 3×3×2 worked example is
also included in `dev/3d.txt` and `dev/3ds1.txt` (`Tot OF = 0, Max OF = 0, WL = 14`).

All 16 circuits count, including the eight development circuits.

Route every multi-tile net (up to 1,000 pins) on a 3D multi-layer global
routing grid with per-layer capacities, minimum wire widths/spacings, and
congestion blockages. **Minimise total overflow first, then maximum overflow,
then timed routed wirelength for zero-overflow solutions (via cost 1 per
layer transition).** Lower is better. Use one program with the same settings
across all cases.

| Case | Grid (`X × Y × L`) | Nets | Split |
| --- | --- | ---: | --- |
| `adaptec1` | 324 × 324 × 6 | 219,794 | public |
| `adaptec2` | 424 × 424 × 6 | 260,159 | public |
| `adaptec3` | 774 × 779 × 6 | 466,295 | public |
| `adaptec4` | 774 × 779 × 6 | 515,304 | public |
| `adaptec5` | 465 × 468 × 6 | 867,441 | public |
| `newblue1` | 399 × 399 × 6 | 331,663 | public |
| `newblue2` | 557 × 463 × 6 | 463,213 | public |
| `newblue3` | 973 × 1256 × 6 | 551,667 | public |

## Program interface

```
./submit <input.3d.gr> <output>
```

Write your routing to `<output>` as a plain-text file.

## Input

The input is an ASCII global routing graph (Labyrinth-3D format):

```
grid <X> <Y> <L>
vertical capacity <v_1> ... <v_L>
horizontal capacity <h_1> ... <h_L>
minimum width <w_1> ... <w_L>
minimum spacing <s_1> ... <s_L>
via spacing <vs_1> ... <vs_L>
<lower_left_x> <lower_left_y> <tile_width> <tile_height>

num net <N>
<net_name> <net_id> <num_pins> <min_width>
  <pin_x> <pin_y> <layer>
  ...
<num_capacity_adjustments>
<col1> <row1> <layer1> <col2> <row2> <layer2> <reduced_capacity>
...
```

- **Layers are 1-based (`1` through `L`)** in all benchmark files, capacity
  adjustments, and route outputs.
- Pin coordinates `(x, y)` map to tile indices
  `gx = floor((x - lower_left_x) / tile_width)` and
  `gy = floor((y - lower_left_y) / tile_height)`, with `0 <= gx < X` and
  `0 <= gy < Y`.
- Preferred routing directions are encoded by zero capacity in the
  non-preferred direction on each layer.
- Routing a net across an edge on layer `l` consumes
  `max(net_min_width, min_width[l]) + min_spacing[l]` units of edge capacity.
- Capacity adjustments replace the default capacity between two adjacent tiles
  on the specified layer.
- Nets with **more than 1,000 pins** and nets
  whose pins all lie in the **same `(gx, gy)` tile** do not need to be routed.

## Output

Write one block per routed net, terminated by `!` on its own line:

```
<net_name> <net_id> [<segment_count>]
(x1,y1,l1)-(x2,y2,l2)
...
!
```

- `<net_name>` must match the input net name exactly, and each net may appear
  at most once. Use the input net ID and count the segments if you provide
  the optional count. Both numbers are advisory. The name identifies the
  net and the actual segments up to `!` determine the routing.
- Every endpoint `(x, y, l)` uses design coordinates `(x, y)` inside the grid
  region (`lower_left_x <= x < lower_left_x + X * tile_width`,
  `lower_left_y <= y < lower_left_y + Y * tile_height`) and a **1-based** layer
  index `1 <= l <= L`.
- After converting `(x, y)` to tile coordinates `(gx, gy)`, each segment must
  change in **exactly one** coordinate:
  - Horizontal wire: `gx1 != gx2`, `gy1 == gy2`, `l1 == l2`
  - Vertical wire: `gy1 != gy2`, `gx1 == gx2`, `l1 == l2`
  - Via: `l1 != l2`, `gx1 == gx2`, `gy1 == gy2`
- Diagonal segments and zero-length (same tile and layer) segments are illegal.

Example (`dev/3ds1.txt`):

```
A 0 14
(5,5,1)-(15,5,1)
(15,5,1)-(15,5,2)
...
(25,5,2)-(25,5,1)
!
```

## Hard constraints

Violating any of these rules makes the case invalid:

1. **Complete routing.** Every net with `<= 1000` pins that spans more than one
   `(gx, gy)` tile must be routed.
2. **Connected single component and full pin attachment.** For every routed net
   with `<= 1000` pins, all segments must form a single connected component
   with no disjoint segments, and every pin's `(gx, gy, layer)` tile must be
   attached to that component.
3. **Valid grid and layer bounds.** Every segment endpoint must lie within the
   declared tile grid and 1-based layer range `1..L`, with no diagonal or
   zero-length segments, no duplicate net blocks, and every block terminated by
   `!`.

Edge capacity overflow is a **soft** primary objective rather than a hard
legality failure, though zero overflow is the main goal.

## How you are scored

The evaluator reports three metrics.

- **`Tot OF` (total overflow)**: sum of `max(0, usage - capacity)` over all
  horizontal and vertical grid edges across all layers.
- **`Max OF` (maximum overflow)**: maximum single-edge overflow across the
  entire grid.
- **`WL` (wirelength)**: sum of tile-to-tile wire segment lengths plus via cost
  `k = 1` per adjacent layer transition (`|l2 - l1|`).

Rank routes as follows.

1. Compare **`Tot OF`** first (lower is better).
2. Break ties by **`Max OF`** (lower is better).
3. Equal positive overflow on both measures gives a tie. When both routes
   have zero overflow, break ties by timed wirelength:

   $$\text{timed\_WL} = \text{WL} \times \left(1 + \operatorname{clamp}\left(0.04 \log_2 \frac{t}{\text{median\_}t},\,-0.1,\,0.1\right)\right)$$

   where $t$ is wall-clock solver runtime and the median uses valid solver
   times on the same circuit.

Sum the ranks on the 16 circuits. The smallest sum wins.
Development feedback reports total overflow as `objective` and the three
raw measurements in `detail`.

## About the tools you are given

In development you can run the Perl evaluator directly.

```
perl /devtool/eval*.pl <input.3d.gr> <your routing.out>
```

`./devscore <submission> [--case adaptec1|adaptec2|adaptec3|adaptec4|adaptec5|newblue1|newblue2|newblue3]`
runs your solver from the directory containing its executable and scores the
output using the Perl evaluator. It defaults to `adaptec1`. `./devscore` waits for the verdict.

## Final execution environment

The judge runs your frozen submission in `/sub` (the working directory,
**read-only**) with only the current case's input, also read-only. Write the
answer as a readable regular file at the output path supplied in the arguments.
Its parent is writable. Use that writable output directory or `/tmp` for
compilation and scratch. Compile during development or explicitly put runtime
build products in a writable directory. Locate packaged helper files relative
to your executable, never under the former `/work` path.

The solver time limit is **86,400 seconds** per case (wall time).
At the limit, the solver stops and the case fails even if output exists.
`./devscore` applies the same solver limit.

The solver has **128 GiB RAM** and **4 CPU cores** per case. The CPU count is a quota: the container still reports the host's processors, so set your thread count explicitly. `./submit` must exit with status 0 and write the required output file. An evaluation failure caused by your output fails that case as `INVALID`. An evaluation failure unrelated to your output leaves the case unscored. The final solver runs on the same toolchain as this container (Python 3.11, GCC/G++ 14, Make and Perl, no third-party Python packages). Package what your solver needs. The Perl script is available during development only; the final solver has no evaluator.

## Complete format specification

Use `dev/FORMAT_3D_EXAMPLE.txt` alongside `dev/3d.txt` and `dev/3ds1.txt` for
the worked 3D example (remembering that all files use 1-based layer
indices). The routing, scoring and execution rules above apply to this task.
