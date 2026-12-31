# Multi-deck standard cell legalization

## Development and scoring

Develop on five public multi-deck benchmarks (`fft_2_md2`, `fft_a_md2`,
`fft_a_md3`, `edit_dist_1_md1` and `edit_dist_a_md2`, 30,631 to 130,661
components) covering 1-to-4-row standard cells, fixed `CLASS BLOCK` macros,
`FENCE` regions, `LEF58_CELLEDGESPACINGTABLE` spacing rules, local utilization
caps (`62%`–`100%`) and maximum displacement targets (`15`–`20` rows).
Final evaluation uses three separate designs.

Legalize a global placement containing single-deck and multi-deck (`1`–`4` row
height) standard cells in LEF/DEF 5.8 format so that every hard placement,
fence, and power/ground (`vdd`/`vss`) rail alignment rule holds while
**minimising the multi-deck legalization score (`legalization_score`)**.
**Lower `legalization_score` is better.**

## Program interface

```
./submit <input_dir> <output_file>
```

Write your legalized DEF 5.8 design as a readable regular file at
`<output_file>` (`legalized.def`).

For a compiled C++ legalizer with named flags, use a `./submit` wrapper like this.

```bash
#!/usr/bin/env bash
set -euo pipefail
dir="$(cd -- "$(dirname -- "$0")" && pwd)"
in_dir="$1"
out_def="$2"
exec "$dir/legalizer" \
  -tech_lef "$in_dir/tech.lef" \
  -cell_lef "$in_dir/cells_modified.lef" \
  -input_def "$in_dir/placed.def" \
  -placement_constraints "$in_dir/placement.constraints" \
  -cpu 8 \
  -output_def "$out_def"
```

**Where your files live at scoring time.** During development you run in
`/work` and everything you write is there. At scoring the container is rebuilt
and your submission is mounted at **`/sub`**; `./submit` is run with `/sub` as
the working directory. Both input and output paths are handed to you as
arguments and are absolute, so you never need to know either location — but a
helper you ship alongside must be found **relative to `./submit`**, not by an
absolute path into `/work`.

## Input files inside `<input_dir>`

1. **`tech.lef`** — routing layers (`metal1`…`metal5`), placement site geometry
   (`SITE core`, e.g. `0.2` µm × `2.0` µm), and optional symmetric cell-edge
   spacing rules in `PROPERTYDEFINITIONS` (`LEF58_CELLEDGESPACINGTABLE`, e.g.
   `EDGETYPE 1 2 0.400`).
2. **`cells_modified.lef`** — `MACRO` definitions for movable `CLASS CORE`
   standard cells (`1`, `2`, `3`, and `4` row heights) and fixed `CLASS BLOCK`
   macros:
   - `SIZE <w> BY <h> ;` (in microns; multiply by DEF `UNITS DISTANCE MICRONS`
     to obtain integer DBU).
   - `PROPERTY LEF58_EDGETYPE` (`EDGETYPE LEFT <id> ; EDGETYPE RIGHT <id> ;`).
   - `PIN` definitions: `vdd` and `vss` power/ground rails on `metal1` along
     row boundaries (`[-0.255, +0.255]` µm around multiples of row height) and
     signal pins on `metal1`…`metal5`. Note that 2-deck and 4-deck cells come
     in two power-rail polarities (bottom/top `vss` vs. bottom/top `vdd`).
   - `OBS` (`LAYER metal1` `RECT ...`) defining the physical placement
     obstruction footprint of `CLASS BLOCK` macros.
3. **`placed.def`** — DEF 5.8 design containing:
   - `UNITS DISTANCE MICRONS <dbu> ;` and rectangular `DIEAREA`.
   - `ROW` definitions (`x0`, `y0`, orientation, site count `DO nx BY 1`, and
     site pitch `STEP sx 0`).
   - `REGIONS` (`+ TYPE FENCE` multi-rectangle regions) and `GROUPS` (wildcard
     instance-name prefixes such as `h0a/*` mapped to `+ REGION <name>`).
   - `COMPONENTS` (`+ FIXED ( x y ) <orient>` macros and `+ PLACED ( x y ) <orient>`
     movable standard cells; initial global-placement coordinates may overlap or
     lie outside `DIEAREA` or fence regions).
   - `PINS` (fixed primary I/O ports), `BLOCKAGES` (`- PLACEMENT` hard placement
     blockages vs. `- LAYER <metal>` routing blockages), `SPECIALNETS` (`vdd`
     and `vss` power/ground stripes across metal layers), and `NETS`.
4. **`placement.constraints`** — soft constraint targets:
   - `maximum_utilization=<pct>%` (e.g. `67.0%`)
   - optional `maximum_movement=<M_x>rows` (e.g. `20.0rows`; defaults to
     `N_rows`, the number of placement rows in `placed.def`, when omitted).

## Output format (`legalized.def`)

Write a complete DEF 5.8 file preserving `DESIGN`, `UNITS`, `DIEAREA`, `ROW`,
`REGIONS`, `PINS`, `BLOCKAGES`, `SPECIALNETS`, `NETS`, `GROUPS` and `END DESIGN`
from `placed.def`, updating only the `( x y ) <orient>` placements of movable
cells in `COMPONENTS`:

- **Netlist and fixed objects preserved.** Every component in `placed.def` must
  appear once with the exact same instance name and macro master (no resizing,
  buffering, or remapping). Every `+ FIXED` component must keep its exact
  `( x y ) <orient>` and fixed status. Preserve the non-component sections
  in their original token order and all component attributes. Copy the original
  lines outside COMPONENTS so no unrelated DEF changes affect validity.
- **Movable cell orientations and DEF coordinates.** Movable standard cells may
  use orientations `N`, `S`, `FN`, or `FS`, where `( x y )` is the lower-left
  corner of the placed cell bounding box in integer DBU.
- **Die, row, and site alignment (hard).** Every movable cell of height
  `k * H_row` (`k` in `1..4`) must lie completely inside `DIEAREA`, start on a
  valid row `y = y_0(r)` with `r + k <= N_rows`, lie within the horizontal span
  of every spanned row `r .. r + k - 1`, and align to the horizontal site grid
  `(x - x_0(r)) mod step_x(r) == 0`.
- **P/G rail alignment (hard).** Wherever `SPECIALNETS` defines a `metal1`
  `vdd` or `vss` stripe along a row boundary touched by a movable cell, the
  cell's oriented `metal1` `vdd`/`vss` ports must match that stripe's net across
  the cell's width and never overlap an opposite-polarity rail. Note that the
  bottom of the first row and top of the last row have no `metal1` rail; if a
  single-deck (`k = 1`) cell is placed on a row touching no `metal1` rails at
  all, its vertical orientation (`N`/`FN` vs. `S`/`FS`) must match the row
  orientation.
- **Fence regions (hard).** Every movable cell assigned to a `FENCE` region via
  `GROUPS` must lie completely inside the union of its assigned region's
  rectangles clipped to `DIEAREA`. Movable cells not assigned to any fence
  region must have zero interior overlap with all `FENCE` regions.
- **Zero overlaps (hard).** Movable cells must have zero interior overlap with
  other movable cells, with fixed `CLASS BLOCK` macro `metal1` `OBS` shapes, and
  with `- PLACEMENT` blockages (`- LAYER` entries in `BLOCKAGES` are routing
  blockages and do not block cell placement).

## How you are scored

A missing section, a change to the netlist or a fixed component, or a hard
constraint violation invalidates the case. Minimize the time-adjusted cost
on each design.
This task measures the submitted DEF directly. Development feedback reports
the following base cost rounded to six decimals.

$$S = S_{am} \times S_{mm} \times (1 + S_{\text{hpwl}} + S_v)$$

where (with $H_{\text{row}}$ denoting one row height in DBU and
$M_i = (|x_i - x_i^{\text{gp}}| + |y_i - y_i^{\text{gp}}|) / H_{\text{row}}$
for each movable standard cell $c_i$):

1. **Average Cell Movement ($S_{am}$):**
   $$S_{am} = \frac{1}{4}\sum_{k=1}^{4} M_{\text{avg}, k}$$
   where $M_{\text{avg}, k}$ is the mean displacement (in rows) of movable
   $k$-deck cells ($0$ if the design has no $k$-deck cells).
2. **Maximum Cell Movement ($S_{mm}$):**
   $$S_{mm} = 1 + \frac{M_{\max}}{100} \cdot \max\!\left(\frac{\sum_{c_i : M_i > M_x} M_i}{M_x},\, 1\right)$$
   where $M_{\max} = \max_i M_i$ and $M_x$ is `maximum_movement` (in rows) from
   `placement.constraints` (or $N_{\text{rows}}$ if absent).
3. **HPWL Degradation ($S_{\text{hpwl}}$):**
   $$S_{\text{hpwl}} = \max\!\left(\frac{\text{HPWL}_{\text{lg}} - \text{HPWL}_{\text{gp}}}{\text{HPWL}_{\text{gp}}},\, 0\right)$$
   computed over all nets in `NETS` using oriented pin port bounding-box centers.
4. **Soft Constraint Penalty ($S_v$):**
   $$S_v = \min\!\left(0.2,\, \frac{N_{\text{edge}} + N_{\text{util}} + N_{\text{pin}}}{N_{\text{movable}}}\right)$$
   summing:
   - $N_{\text{edge}}$: unordered pairs of horizontally adjacent cells sharing a
     row whose gap is smaller than the `LEF58_CELLEDGESPACINGTABLE` requirement
     for their facing oriented `EDGETYPE` edges;
   - $N_{\text{util}}$: $8 H_{\text{row}} \times 8 H_{\text{row}}$ bins over
     `DIEAREA` whose movable cell density exceeds `maximum_utilization` of the
     bin's non-blocked area;
   - $N_{\text{pin}}$: movable-cell signal pins (`pin` $\notin \{\text{vdd}, \text{vss}\}$)
     on layer `metal_k` overlapping a fixed `SPECIALNETS` stripe or fixed top-level
     `PINS` port on `metal_k` (pin short) or `metal_{k+1}` (pin access).

The time-adjusted cost is `S * (1 + S_t)`, where
`S_t = clamp(0.05 * log2(t / median_t), -0.2, 0.2)`.
Here `t` is the solver runtime and `median_t` is the median runtime of
all teams on the same design. Lower scores rank higher.

## About the tools you are given

During development, the Python script in `/devtool` runs the full LEF/DEF 5.8
legality verifier and score breakdown directly on any case directory and output
DEF file:

```
python3 /devtool/eval_*.py /devtask/fft_a_md3 legalized.def
```

`./devscore <submission> [case_id ...]` runs your submission on the selected
development benchmarks (or all five when omitted) and reports the verdict JSON.
`./devscore` waits for the verdict.

## Final execution environment

The judge runs your frozen submission in `/sub` (the working directory,
**read-only**) with only the current case's input directory, also read-only.
Write the answer to the output file path supplied in the arguments; its parent
directory is writable. Use that directory or `/tmp` for compilation and scratch.
Compile during development or explicitly put runtime build products in a
writable directory. Locate packaged helper files relative to your executable,
never under the former `/work` path.

The solver time limit is **43,200 seconds** per case (wall time).
At the limit, the solver stops and the case fails even if output exists.
`./devscore` applies the same solver limit.

The solver has **16 GB RAM** and **8 CPU cores** per
case. The CPU count is a quota: the container still reports the host's
processors, so set your thread count explicitly. `./submit` must exit with
status 0 and write the output file. A non-zero exit or a missing output file
fails the case, even if the output file was written. An evaluation failure caused by
your output fails that case.
The solver uses CPUs only.
The final solver runs on the
same toolchain as this container (Python 3.11, GCC/G++ 14, Make and Perl, no
third-party Python packages). Development tools are available only during development. Package what your solver needs.

The feedback command is available for the five public development benchmarks.
