# 3D placement with D2D vertical connections

## Development and scoring

Use `case1` through `case4` to develop. Final evaluation uses the four
public cases and three held-out cases. Submit one main executable for all
seven cases. Minimize total half-perimeter wirelength (HPWL).

Two dies of equal size are stacked face to face and connected on their top-most
bonding layer by hybrid bonding terminals. All instances are single-row-height
standard cells (no macros, no fixed obstacles). The two dies may use different
technology libraries with identical logical cell and pin names but different
cell dimensions and pin offsets. Write a program that partitions all instances
between the top and bottom dies, places and legalizes standard cells onto rows
on both dies, and places one hybrid bonding terminal for each cross-die net.

## Program interface

```
./submit <input.txt> <output.txt>
```

Write your answer as a readable regular file at `<output.txt>`
(**`placement.txt`**). A symbolic link at that path is invalid.

- both dies share one coordinate system whose lower-left corner is `(0, 0)`:
  the same `(x, y)` on top and bottom dies represents the same physical spot

## Input

The sections appear in this order:

```
NumTechnologies <n>
  Tech <techName> <libCellCount>
    LibCell <libCellName> <sizeX> <sizeY> <pinCount>
      Pin <pinName> <pinLocationX> <pinLocationY>
DieSize <llx> <lly> <urx> <ury>
TopDieMaxUtil <percent>
BottomDieMaxUtil <percent>
TopDieRows <startX> <startY> <rowLength> <rowHeight> <repeatCount>
BottomDieRows <startX> <startY> <rowLength> <rowHeight> <repeatCount>
TopDieTech <techName>
BottomDieTech <techName>
TerminalSize <sizeX> <sizeY>
TerminalSpacing <spacing>
NumInstances <n>
  Inst <instName> <libCellName>
NumNets <m>
  Net <netName> <numPins>
    Pin <instName>/<libPinName>
```

- All cells are standard cells of single row height for their assigned die's
  technology (`TopDieTech` or `BottomDieTech`). There are at most two
  technologies (`TA` and `TB`), each defining the same logical cell names.
- `Pin` lines under `LibCell` give integer pin offsets from the cell's
  lower-left corner; `Pin` lines under `Net` reference `<instName>/<libPinName>`.
  Each pin belongs to at most one net.
- A `*DieRows` line defines `repeatCount` horizontal rows stacked upward from
  `(startX, startY)` with step `rowHeight` and width `rowLength`. Rows start at
  `(0, 0)` and span the die width; `rowHeight * repeatCount` may be slightly
  less than `ury` (leaving a gap smaller than one row height at the top edge).
- `TerminalSize` width and height are even integers so terminal centres lie on
  integer coordinates.
- Blank lines and trailing spaces may appear; parse the file by whitespace
  tokens.

## Output

Write the three sections once, in this order, even when a section count is zero.
All coordinates are integers.

```
TopDiePlacement <count>
  Inst <instName> <x> <y>
BottomDiePlacement <count>
  Inst <instName> <x> <y>
NumTerminals <count>
  Terminal <netName> <x> <y>
```

- Each `<count>` is the number of records in its section. Put each record on
  its own line and keep each section's records consecutive.
- Instance coordinates `(x, y)` give the **lower-left corner** of the cell.
  Cells cannot be rotated, flipped or mirrored, and no orientation token is
  written.
- Terminal coordinates `(x, y)` give the **centre** of the hybrid bonding
  terminal.

## What the legality rules are

A violation makes that case invalid.

1. Every instance in the input is placed on **exactly one** die and lies
   completely inside `DieSize`.
2. Every instance is aligned to a placement row of its assigned die (its `y`
   equals one of that die's row coordinates and its horizontal span fits within
   the row).
3. No two instances on the same die overlap (touching edges are allowed).
4. Each die's utilization does not exceed its `MaxUtil`:
   `sum(area of cells on die in that die's technology) / die_area <= MaxUtil / 100`.
5. Every net with pins on both dies has **exactly one** hybrid bonding terminal
   in `NumTerminals`. Each terminal must name a net from the input, and no net
   may have multiple terminals.
6. Every hybrid bonding terminal is a rectangle of size `TerminalSize` centred
   at `(x, y)`. No two terminals may be closer than `TerminalSpacing`, and
   every terminal must maintain at least `TerminalSpacing` clearance from all
   four edges of `DieSize` (the `TerminalSize` box expanded by `TerminalSpacing`
   on every side stays inside `DieSize` and does not overlap another terminal's
   unexpanded box; touching is allowed). Terminals lie on the top-most bonding
   layer and may overlap standard cells.

## How you are scored

```
total_hpwl = HPWL(top die) + HPWL(bottom die)
```

For each die, every net that has pins on that die contributes the
half-perimeter of the bounding box covering all of its pins on that die plus,
if the net has a hybrid bonding terminal, the terminal's centre `(x, y)`.
Development feedback reports `total_hpwl` as `objective`. **Lower is better.**

Rank teams by increasing sum of `total_hpwl` across all seven
cases. Runtime contributes no cost.
A single invalid case leaves the team unranked overall. Legal results on
other cases retain their individual scores.

## Development cases

The public inputs are at `/devtask/case1.txt` through `/devtask/case4.txt`:

- `case1`: 8 instances, 6 nets (small format-check design)
- `case2`: 2,735 instances, 2,644 nets
- `case3`: 44,764 instances, 44,360 nets
- `case4`: 220,845 instances, 220,071 nets

Use `./devscore <submission> [--case case1|case2|case3|case4]` for a
development verdict on a public case (defaults to `case1`). `./devscore` waits for the verdict.

Development feedback and final scoring use `ProblemB_evaluator_0719` for every
case. For a direct check in development, run `/devtool/evaluator <input> <output>`
with writable copies of both files.

## Final execution environment

The judge runs your frozen submission in `/sub` (the working directory,
**read-only**) with only the current case's inputs, also read-only. Write the
answer to the output path supplied in the arguments; its parent is writable.
Use that writable output directory or `/tmp` for compilation and scratch.
Compile during development or explicitly put runtime build products in a
writable directory. Locate packaged helper files relative to your executable,
never under the former `/work` path.

The solver time limit is **3,600 seconds** per case (wall time).
At the limit, the solver stops and the case fails even if output exists.
`./devscore` applies the same solver limit.

The solver has **128 GiB RAM** and **8 CPU cores** per case. The CPU count is a quota: the container still reports the host's processors, so set your thread count explicitly. `./submit` must exit with status 0 and write the required output file. An evaluation failure caused by your output fails that case as `INVALID`. A failure of the evaluation service leaves the case unscored. The final solver runs on the same toolchain as this container (Python 3.11, GCC/G++ 14, Make and Perl, no third-party Python packages). Package what your solver needs.
