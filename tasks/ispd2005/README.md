# Standard-cell placement

## Development and scoring

The development designs are `adaptec1` and `adaptec3`. Final scoring uses six designs.
For each design, divide the legal placement's
HPWL by the lowest legal HPWL on that design. Minimise the sum of the
six ratios.

Place movable standard cells and macros into rows so that nothing overlaps and
the total half-perimeter wirelength (HPWL) is as small as possible. **Lower is
better.**

## Program interface

```
./submit <input_dir> <output_dir>
```

Write your placement as a readable regular file at `<output_dir>/output.pl`.

## Input: Bookshelf files

The input directory holds `<name>.nodes`, `<name>.nets`, `<name>.pl`,
`<name>.scl`, `<name>.aux` and `<name>.wts`, where `<name>` is the benchmark's
name. `.aux` lists the files. `.wts` contains only a header. Every net has weight 1.

Use `<name>.pl` for the fixed terminal positions and as the initial file in the
tool commands below. **Every movable object starts at the placeholder
position `(0, 0)`.**

```
# .nodes
UCLA nodes 1.0
NumNodes :   255023
NumTerminals :   566
    o0         24    12                     <- movable objects first
    o254457    96   576  terminal          <- terminals last
```

A row of `.nodes` is `<name> <width> <height>`, with the literal word
`terminal` appended for terminals. **A terminal's position must not change.**
A movable cell can span multiple rows.

```
# .pl
UCLA pl 1.0
 o254457   12776   29 :  N /FIXED
```
`<name> <x> <y> : <orientation>`, with `/FIXED` appended for terminals.
Coordinates are the **lower-left corner**.

```
# .scl
UCLA scl 1.0
NumRows : 1170
CoreRow Horizontal
  Coordinate    :   616
  Height        :   12
  Sitewidth     :    1
  SubrowOrigin  :    609   NumSites  :  14054
End
```
Rows are horizontal strips that span x from `SubrowOrigin` to
`SubrowOrigin + NumSites` (`Sitewidth` is 1); some rows are shorter than
others. A cell placed at row y occupies `[y, y+height)`.

```
# .nets
UCLA nets 1.0
NumNets : 266009
NumPins : 1069482
NetDegree : 19   n0
	o226373	O : -3.500000	2.000000
	o4093	I : -3.000000	5.000000
```
Each pin is `<object> <direction> : <x_offset> <y_offset>`; the offset is
measured from the center of the object.

## Output

A Bookshelf `.pl` file with every object in `.nodes` exactly once, at a legal
position. Blank lines, full-line comments starting with `#`, and the
`UCLA pl 1.0` header are allowed.

```
UCLA pl 1.0
 o0   1234   567 :  N
```

Coordinates are integers. **The orientation field may be omitted; if present
it must be `N`.** Rotated or mirrored cells make the case invalid. The
`/FIXED` marker is optional for a terminal in the output.

## How you are scored

1. **Legal first.** Every object placed exactly once; every cell inside the
   placement area, within the x-range of every row it spans and within the
   vertical extent of the rows. Each movable cell's bottom and top must align
   with row boundaries. Cells and macros must avoid other movable objects and
   fixed terminals. Terminals must stay in place. Rectangle edges may
   touch. A violation rejects the case, which gets no HPWL. A placement that
   causes scoring to fail also invalidates that case.
2. **Then HPWL.** For each net, (max x - min x) + (max y - min y) over its
   pins, summed over all nets with weight 1. A pin sits at the object's
   lower-left corner plus half its width and height plus the pin offset; a
   single-pin net contributes 0.

## About the tools you are given

Development feedback and final scoring use `legal.pl` and `hpwl.pl`.
To run the supplied tools directly, use the following commands.

```
perl /devtool/legal.pl <nodes> <initial.pl> <your.pl> <scl> <numRows>
perl /devtool/hpwl.pl  <nodes> <initial.pl> <your.pl> <nets>
```

Use `./devscore` for the full legality verdict.

Use `./devscore <submission> --case adaptec3` to score a placement on
`adaptec3`. Omit the case option for `adaptec1`. The input files are in
`/devtask/adaptec1` and `/devtask/adaptec3`. The command returns 0 for `VALID`,
1 for a rejected or failed submission, and 2 when trusted feedback is
unavailable. HPWL is reported only for a legal placement.

Without a verdict, `./devscore` exits with status 2 and gives no HPWL.

## Final execution environment

The judge runs your frozen submission in `/sub` (the working directory,
**read-only**) with only the current case's inputs, also read-only. Write the
answer to the output directory supplied in the arguments; it is writable.
Use that directory or `/tmp` for compilation and scratch.
Compile during development or explicitly put runtime build products in a
writable directory. Locate packaged helper files relative to your
executable, never under the former `/work` path.

The solver time limit is **3,600 seconds** per case (wall time).
At the limit, the solver stops and the case fails even if output exists.
`./devscore` applies the same solver limit.

The solver has **128 GiB RAM** and **1 CPU** per case.
The CPU count is a
quota: the container still reports the host's processors, so set your thread count
explicitly.
`./submit` must exit with status 0 and write the required output file.
The final solver runs on the same toolchain as this container (Python 3.11, GCC/G++ 14, Make and Perl, no third-party Python packages). The checkers are available only during development. Package what your solver needs.
