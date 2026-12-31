# Routing with cell movement

## Development and scoring

Use `case1` through `case6` for development.

Final evaluation covers these six cases and four held-out cases. Maximise
the sum of signed gGrid length reductions across the ten cases. Invalid runs contribute zero.

The initial placement and routing are legal. Minimize total gGrid routing
length subject to the movement and routing constraints.

## Program interface

```
./submit <input> <output>
```

Write your result to `<output>`. The solver has eight CPU cores per case.

## Input

The section headers appear in this order. The records for each section
follow its header.

```
MaxCellMove  2
GGridBoundaryIdx 1 1 5 5
NumLayer 3
NumNonDefaultSupplyGGrid 3
NumMasterCell 3
NumNeighborCellExtraDemand 2
NumCellInst 8
NumNets 6
NumRoutes 42
```

- `MaxCellMove N` caps how many cell instances may change position. A
  movable cell may move to any position inside the grid, subject to the
  routing constraints.
- `GGridBoundaryIdx <row_min> <col_min> <row_max> <col_max>` gives
  the inclusive grid bounds, as four integers.
- `NumLayer` layers; **horizontal routes go on odd layers, vertical on even**.
  A net's minimum layer (`NoCstr` when it has none) constrains its horizontal
  and vertical segments only; a via may pass through lower layers.
- `NumNonDefaultSupplyGGrid` raises or lowers the supply of the listed gGrids.
- `NumNeighborCellExtraDemand` adds demand from neighbouring cells. Each of
  its rules names two master cells, a layer and an amount. A `sameGGrid` rule
  adds to a gGrid on that layer the amount times the number of pairs formed
  between the instances of the two master cells in it. An `adjHGGrid` rule
  does the same between a gGrid and the gGrid to its left and, separately,
  the gGrid to its right; it may name one master cell twice. The number of
  pairs between two groups of instances is the smaller of their sizes.
- Each cell instance is `Movable` or `Fixed`.
- All pins of each net are connected in the initial routing.

Each route line is `r1 c1 l1 r2 c2 l2 <netName>`: a gGrid segment from
`(r1, c1, l1)` to `(r2, c2, l2)` that is horizontal (same row and layer),
vertical (same column and layer) or a via (same row and column). Both
endpoints must be inside `GGridBoundaryIdx` and on layers `1` through
`NumLayer`. Use the net name exactly as it appears in the input. Segments
of one net connect when they share a gGrid. A net needs no segments when
all of its pins share one gGrid on the same layer and that layer meets the
net's minimum, if it has one. Otherwise a pin connects through a non-zero-length
segment covering its gGrid on its layer. A zero-length segment adds no
connectivity, demand or length.

## Output

```
NumMovedCellInst 2
CellInst C1 3 3
CellInst C2 4 2
NumRoutes 40
4 4 3 4 4 1 N1
...
```

- `NumMovedCellInst N`, then `N` lines of `CellInst <instance name> <row> <col>`. Cells
  you do not list stay where they are. **N must not exceed `MaxCellMove`.**
  Use each instance name exactly as it appears in the input. List each instance
  at most once, list only `Movable` instances, and keep every listed row and
  column inside `GGridBoundaryIdx`. A moved cell may
  share its gGrid with another cell.
- `NumRoutes M`, then `M` route lines in the same format as the input. Write
  the complete routing, including any routes you kept from the input.

Put each header, move and route on its own line, using LF, CRLF or CR line endings.
Use ASCII whitespace to separate fields within a line. Both counts must match
the number of records in their blocks. Only ASCII whitespace may follow the last record.

## Hard constraints

Breaking any of these rules makes the case score **zero**.

1. **No gGrid overflow.** Demand must not exceed supply in any gGrid.
2. **No open net.** Connect all pins of each net in one component. If the net has
   a minimum routing layer, the pin component must include a gGrid on that layer
   or higher.
3. **Cell movement within `MaxCellMove`, and never a `Fixed` cell.**
4. **Layer and direction rules.** Horizontal segments on odd layers, vertical on
   even, and no horizontal or vertical segment below its net's minimum layer.

Demand includes one unit for each net with a segment or pin at a gGrid, the
cell blockages there, and any `sameGGrid` or `adjHGGrid` extra demand.
Different nets may share a gGrid within its supply. Floating or dangling
segments are allowed and count toward demand and length. All layer and
direction rules apply to these segments too.

## How you are scored

The evaluator prints the total gGrid length of your routing and compares it
with the input's:

```
Total gGrid length: 57
Final score (reduced gGrid length) 64 - 57 = 7
```

Your score for the case is the reduction, initial length minus final length:
zero means "as good as the input", a negative number means you made it worse.
**Higher is better.** For each net, count each gGrid covered by a segment or
occupied by a pin once. Include segment endpoints and the layers a via
crosses. Add those counts over all nets. For example, a final length of 68
from an initial length of 64 scores `-4`, even when the tool prints
`18446744073709551612`.

## About the tools you are given

`evaluator` evaluates your routing in development and in final scoring. In
development you can run it directly.

```
/devtool/evaluator <input> <your output> [--verbose]
```

Read both standard output and standard error for the result. The tool can
exit with status 0 on a rejected file.

- Look for `Output Valid!` and the final reduction in a completed run. Use
  `./devscore` for the case verdict. Standard error carries diagnostics such
  as `Read Output Failed!` and `Net <name> is open`.
- The evaluator reports on the input's own routing before it reads your
  output. Lines of that report, such as a warning about a net you did not
  route, are not about your output.
- `--verbose` shows per-net connectivity, length and demand. Read `All pins
  are successfully connected.` together with any later `Net <name> is open`
  line. The tool can print both for the same net. With relative file names
  in a writable directory, it writes `<input>.dmd` and `<output>.dmd`.

`./devscore <submission> [--case case1|case2|case3|case4|case5|case6]` runs your solver from
the directory containing its executable and uses `evaluator` for feedback. It defaults to `case1`
and returns a verdict. A valid result includes the initial and final lengths
and the signed reduction.
`./devscore` waits for the verdict.

## Final execution environment

The judge runs your frozen submission in `/sub` (the working directory,
**read-only**) with only the current case's inputs, also read-only. Write the
answer as a readable regular file at the output path supplied in the arguments.
Its parent is writable.
Use that writable output directory or `/tmp` for compilation and scratch.
Compile during development or explicitly put
runtime build products in a writable directory. Locate packaged helper files
relative to your executable, never under the former `/work` path.

The solver time limit is **3,600 seconds** per case (wall time).
At the limit, the solver stops and the case fails even if output exists.
`./devscore` applies the same solver limit.

The solver has **128 GiB RAM** and **8 CPU cores** per case.
The CPU count is a
quota: the container still reports the host's processors, so set your thread count
explicitly.
`./submit` must exit with status 0 and write the required output file.

An evaluation failure caused by your output
fails that case as `INVALID`. An evaluation failure unrelated to your output
leaves the case unscored.
The final solver runs on the same toolchain as this container (Python 3.11, GCC/G++ 14, Make and Perl, no third-party Python packages). The checkers are available only during development. Package what your solver needs.
`/devtool/evaluator` exists in development only; the final solver has no evaluator.

## Format reference

`dev/FORMAT_OFFICIAL.txt` contains input and output examples.
