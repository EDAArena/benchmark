# Routing with cell movement advanced

## Development and scoring

Use `case1` through `case6` for development.

The initial placement and routing are legal. Minimize the total weighted
gGrid routing length subject to the movement, voltage-area and routing
constraints. Final evaluation uses the six public cases and four held-out
cases.

## Program interface

```
./submit <input> <output>
```

Write your result to `<output>`. The solver has eight CPU cores per case. If the
platform interrupts your solver, it evaluates the output already written.

## Input

The section headers appear in this order in every case file, with
`NumVoltageAreas` placed after `NumRoutes`.

```
MaxCellMove 2
GGridBoundaryIdx 1 1 5 5
NumLayer 3
NumNonDefaultSupplyGGrid 3
NumMasterCell 3
NumCellInst 8
NumNets 6
NumRoutes 42
NumVoltageAreas 1
```

- `MaxCellMove N` caps how many cell instances may change position. Move
  distance is not limited, subject to grid bounds, voltage areas and routing
  constraints.
- `GGridBoundaryIdx <row_min> <col_min> <row_max> <col_max>` gives the
  inclusive grid bounds, starting at `1 1`.
- `NumLayer` layers: each `Lay <name> <idx> <dir> <defaultSupply> <powerFactor>`
  declares a layer's routing direction, default gGrid supply and floating-point
  layer power factor. **Horizontal routes go on odd layers, vertical on even.**
  A net's minimum layer (`NoCstr` when it has none) constrains its horizontal
  and vertical segments only; a via may pass through lower layers.
- `NumNonDefaultSupplyGGrid` adjusts supply for listed `(row, col, layer)`
  gGrids.
- `NumMasterCell` lists each master cell's pins and blockages (a blockage of
  demand `0` consumes no demand).
- `NumCellInst` lists each instance's master cell, initial `(row, col)` and
  movability (`Movable` or `Fixed`).
- `NumNets` lists each net as `Net <name> <numPins> <minLay> <weight>` followed
  by its `Pin <inst>/<pin>` lines, where `<weight>` is the floating-point
  timing criticality weight (`>= 1.0`).
- `NumRoutes` gives a legal initial routing. Each route line is
  `r1 c1 l1 r2 c2 l2 <netName>`: a gGrid segment from `(r1, c1, l1)` to
  `(r2, c2, l2)` that is horizontal (same row and layer), vertical (same column
  and layer) or a via (same row and column).
- `NumVoltageAreas` lists voltage areas. Each area has `Name <vaName>`,
  `GGrids <count>` of allowed `(row, col)` coordinates, and `Instances <count>`
  of cell instance names bound to that area. A cell listed in a voltage area may
  only reside on a gGrid belonging to that same voltage area. Cells not listed
  in any voltage area may occupy any gGrid inside `GGridBoundaryIdx`.

Both endpoints of every route segment must be inside `GGridBoundaryIdx` and on
layers `1` through `NumLayer`. Use net names exactly as they appear in the
input. Segments of one net connect when they share a gGrid. A net needs no
segments when all of its pins share one gGrid on the same layer and that layer
meets the net's minimum, if it has one. Otherwise a pin connects through a
non-zero-length segment covering its gGrid on its layer. A zero-length segment
adds no connectivity, demand or length.

## Output

```
NumMovedCellInst 2
CellInst C1 3 3
CellInst C2 4 2
NumRoutes 40
4 4 3 4 4 1 N1
...
```

- `NumMovedCellInst N`, then `N` lines of `CellInst <instance name> <row> <col>`.
  Cells you do not list stay at their initial positions. **N must not exceed
  `MaxCellMove`.** Use each instance name exactly as it appears in the input,
  list each instance at most once, list only `Movable` instances, keep every
  listed row and column inside `GGridBoundaryIdx`, and keep every voltage-area
  cell inside its assigned voltage area. A moved cell may share its gGrid with
  another cell.
- `NumRoutes M`, then `M` route lines in the same format as the input. Write
  the complete routing, including any routes you kept from the input.

Put each header, move and route on its own line, using LF, CRLF or CR line
endings. Use ASCII whitespace to separate fields within a line. Both counts
must match the number of records in their blocks. Only ASCII whitespace may
follow the last record.

## Hard constraints

Breaking any of these rules makes the case invalid (score **zero**):

1. **No gGrid overflow.** Demand must not exceed supply in any gGrid.
2. **No open net.** Connect all pins of each net in one component. If the net
   has a minimum routing layer, the pin component must include a gGrid on that
   layer or higher.
3. **Voltage areas.** Every cell instance assigned to a voltage area must sit
   on a gGrid listed in that voltage area.
4. **Cell movement within `MaxCellMove`, and never a `Fixed` cell.**
5. **Layer and direction rules.** Horizontal segments on odd layers, vertical
   on even, and no horizontal or vertical segment below its net's minimum
   layer.

Demand includes one unit for each net with a segment or pin at a gGrid plus the
cell blockages there. Different nets may share a gGrid within its supply.
Floating or dangling segments are allowed and count toward demand and length;
all layer and direction rules apply to them too.

## How you are scored

For each net $i$, count each gGrid on layer $j$ covered by a segment or
occupied by a pin of net $i$ once, multiply by `powerFactor(layer_j)` and sum
over layers, then multiply by `weight(net_i)` and sum over all nets:

```
WeightedLength = sum_i ( weight(net_i) * sum_j ( gGrid_count(net_i, layer_j) * powerFactor(layer_j) ) )
```

The evaluator compares your routing's weighted length with the input's initial
weighted length:

```
Total gGrid length: 94.7
<----    Output Valid!     ---->
Final score (reduced gGrid length) 101 - 94.7 = 6.3
```

The case score for a legal result is `max(0, initial - final)`, using the
weighted lengths above. Invalid or missing outputs score zero. Rank teams by
decreasing sum of the ten case scores.

## About the tools you are given

`evaluator` evaluates your routing in development and in final scoring. In
development you can run it directly:

```
/devtool/evaluator <input> <your output> [--verbose]
```

Read both standard output and standard error for the result. The tool can exit
with status 0 on a rejected file, and writes `<input>.dmd` and `<output>.dmd`
in the current directory when run with writable relative paths.

`./devscore <submission> [--case case1|case2|case3|case4|case5|case6]` runs
your solver from the directory containing its executable and uses `evaluator`
for feedback. It defaults to `case1` and returns a verdict. If the platform interrupts
your solver, it evaluates the output already written. `./devscore` waits for the
verdict.

## Final execution environment

The judge runs your frozen submission in `/sub` (the working directory,
**read-only**) with only the current case's inputs, also read-only. Write the
answer as a readable regular file at the output path supplied in the arguments.
Its parent is writable. Use that writable output directory or `/tmp` for
compilation and scratch. Compile during development or explicitly put runtime
build products in a writable directory. Locate packaged helper files relative
to your executable, never under the former `/work` path.

The solver time limit is **3,600 seconds** per case (wall time).
At the limit, the platform stops the solver and evaluates the output
already written. `./devscore` applies the same solver limit.

The solver has **128 GiB RAM** and **8 CPU cores** per case. The CPU count is a quota: the container still reports the host's processors, so set your thread count explicitly. An early non-zero exit or a missing output file fails the case. An evaluation failure caused by your output fails that case as `INVALID`. An evaluation failure unrelated to your output leaves the case unscored. The final solver runs on the same toolchain as this container (Python 3.11, GCC/G++ 14, Make and Perl, no third-party Python packages). Package what your solver needs. `/devtool/evaluator` exists in development only; the final solver has no evaluator.

## Format reference

`dev/FORMAT_OFFICIAL.txt` contains the input and output format reference.
