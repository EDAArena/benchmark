# 3D placement with macros

## Development and scoring

Use `case1` through `case4` to develop. Final evaluation uses four public
and four held-out inputs. A complete total requires a legal placement on
each of the eight designs.

Two dies are stacked face to face and wired with hybrid bonding terminals.
Write a program that decides everything: which die each instance goes on, where
macros sit, where standard cells sit, and where each cross-die net's bonding
terminal goes. **Lower total score is better.**

## Program interface

```
./submit <input.txt> <output.txt>
```

Write your answer as a readable regular file at `<output.txt>`
(**`placement.txt`**). A symbolic link at that path is invalid.

- up to 8 cores per case
- both dies share one coordinate system with the lower-left corner at the
  input's die origin; the same `(x, y)` on the two dies is the same physical
  spot

## Input

A keyword sequence, always in this order:

```
NumTechnologies <n>
  Tech <name> <libCellCount>
    LibCell <isMacro> <libCellName> <sizeX> <sizeY> <pinCount>
      Pin <pinName> <pinLocationX> <pinLocationY>
DieSize <llx> <lly> <urx> <ury>
TopDieMaxUtil <percent>
BottomDieMaxUtil <percent>
TopDieRows <startX> <startY> <rowLength> <rowHeight> <repeatCount>
BottomDieRows <startX> <startY> <rowLength> <rowHeight> <repeatCount>
TopDieTech <name>
BottomDieTech <name>
TerminalSize <sizeX> <sizeY>
TerminalSpacing <spacing>
TerminalCost <value>
NumInstances <n>
  Inst <instName> <libCellName>
NumNets <m>
  Net <netName> <numPins>
    Pin <instName>/<libPinName>
```

`isMacro` is `Y` or `N`. The two dies may use different technologies; the same
logical cell can have different dimensions and pin offsets on each die.

`Pin` rows appear in two contexts -- under a `LibCell` they give that cell's
pin offsets from its lower-left corner, under a `Net` they name an instance
pin. The netlist has no top-level I/O or driver and sink designations.
The files contain blank lines and trailing spaces,
so read them as tokens. A `*DieRows` line declares `repeatCount` rows of
height `rowHeight` stacked from `(startX, startY)`, each `rowLength` wide.
The supplied rows start at `(0, 0)` and span the die width. They may end
below the top of the die. Standard cells are one row high and macros are
rectangles.

## Output

Write each of the three sections once, in this order, even when its count is
zero. Use integer coordinates.

```
TopDiePlacement <count>
  Inst <instName> <x> <y> <orientation>
BottomDiePlacement <count>
  Inst <instName> <x> <y> <orientation>
NumTerminals <count>
  Terminal <netName> <x> <y>
```

Each `<count>` is the number of records in that section. Write each record on
its own line and keep its section's records consecutive. An instance's
coordinates give the lower-left corner of its placed outline. A terminal's
coordinates give its centre.

Std cells must use `R0`. Macros may use `R0`, `R90`, `R180` and `R270`,
rotating counter-clockwise with `(x, y)` at the lower-left of the rotated
outline. For original width `W`, height `H` and pin offset `(px, py)`, the
rotated offsets in `R90`, `R180` and `R270` are `(H - py, px)`,
`(W - px, H - py)` and `(py, W - px)`. **Mirroring is never allowed.**

## What the legality rules are

A violation makes that case invalid.

1. every instance is placed on exactly one die and lies completely inside the
   `DieSize` rectangle
2. no overlaps -- macro against macro, macro against std cell, cell against cell
3. std cells sit on a row of their die, at the row's y, and fit within the row
   length. Macros may be placed anywhere inside the die where they fit.
4. each die's utilisation is at most its `MaxUtil`: the area of the cells
   placed on that die (macros included, in that die's technology) divided by
   the die area. Use the exact ratio.
5. every net that crosses dies has **exactly one** bonding terminal. Each
   terminal names a net in the input. A net confined to one die may have at
   most one terminal, at the same terminal cost.
6. a terminal is a `TerminalSize` square centred on its `(x, y)`. That square
   grown by `TerminalSpacing` on every side must stay inside the die and must
   not overlap another terminal's square; touching the die edge or another
   terminal's square is allowed. Terminals may overlap cells.

## How you are scored

```
initial_score = HPWL(top die) + HPWL(bottom die) + num_terminals x TerminalCost
```

Development feedback reports `initial_score` as `objective`. HPWL is
half-perimeter wirelength over each net's placed pins on each die. A net's
bonding terminal centre counts as a pin on each die.

**Lower is better.**

For each case, the scoring formula adjusts the initial score for runtime.

```
final_score = initial_score * (1 + clamp(0.02 * log2(t / median_t), -0.10, 0.10))
```

`t` is the elapsed time of the submission and `median_t` is the median
elapsed time across teams on the same design. Minimize the sum of the
eight adjusted scores.

## Development cases

The public inputs are at `/devtask/case1.txt` through `/devtask/case4.txt`.
`case1` is a tiny input (8 instances, 6 nets) for getting the format right;
the others have 13,907, 124,265 and 740,243 instances. Paired public and held-out
designs have the same instance and net counts.

Use `./devscore <submission> --case case2` for a development verdict on a
public case. The default is `case1`. The call runs your solver first and then
waits for the verdict.

Development feedback and final scoring use the same evaluator for every
case. For a direct check, run `/devtool/evaluator <input> <output>`
with writable copies of both files.

## Final execution environment

The judge runs your frozen submission in `/sub` (the working directory,
**read-only**) with only the current case's inputs, also read-only. Write the
answer to the output path supplied in the arguments; its parent is writable.
Use that writable output directory or `/tmp` for compilation and scratch.
Compile during development or explicitly put
runtime build products in a writable directory. Locate packaged helper files
relative to your executable, never under the former `/work` path.

The solver time limit is **5,400 seconds** per case (wall time).
At the limit, the solver stops and the case fails even if output exists.
`./devscore` applies the same solver limit.

The solver has **128 GiB RAM** and **8 CPU cores** per case.
The CPU count is a
quota: the container still
reports the host's processors, so set your thread count explicitly.
`./submit` must exit with status 0 and write the required output file.

An evaluation failure caused by your output fails that case as `INVALID`. A failure of the evaluation service leaves the case unscored. The final solver runs on the same toolchain as this container (Python 3.11, GCC/G++ 14, Make and Perl, no third-party Python packages). Package what your solver needs.
