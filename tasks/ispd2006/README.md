# Density-constrained standard-cell placement

## Development and scoring

Use the two sample designs (`adaptec1` and `adaptec3`, target density
`0.6`) during development.

Final scoring uses eight other designs. The target density for
each design is supplied on the command line.

Place all movable standard cells and macros into rows so that the placement is
completely legal (no overlaps, aligned to rows, inside the placement area,
fixed terminals unchanged, `N` orientation only). Minimise the cost,
which accounts for wirelength, density overflow and CPU time.

## Program interface

```
./submit <input_dir> <density_target> <output_dir>
```

`<density_target>` is a decimal number such as `0.6`, `0.5`, `0.8`, or `0.9`.
Write your placement as a readable regular file at `<output_dir>/output.pl`.

## Input: Bookshelf files

The input directory holds `<name>.nodes`, `<name>.nets`, `<name>.pl`,
`<name>.scl`, `<name>.aux`, and `<name>.wts`, where `<name>` is the benchmark's
name. `.aux` lists the files; `.wts` contains only a header (every net has
weight `1`).

Use `<name>.pl` for the fixed terminal positions (marked `/FIXED`) and as the
initial placement file. Every movable object starts at a placeholder position.
If the input directory contains `transformed.list`, the listed macros
are movable. Their final positions count as fixed usage for bin density.

- `.nodes`: `<name> <width> <height> [terminal]`. A terminal's position must
  not change. Some designs include multi-row movable macros.
- `.pl`: `<name> <x> <y> : <orientation> [/FIXED]`. Coordinates are the
  lower-left corner.
- `.scl`: horizontal placement rows with `Coordinate`, `Height`, `Sitewidth`,
  `SubrowOrigin`, and `NumSites`. A cell at row `y` occupies `[y, y + height)`.
- `.nets`: `<object> <direction> : <x_offset> <y_offset>`, measured from the
  center of the object.

## Output

A Bookshelf `.pl` file listing every object in `.nodes` exactly once, at a
legal integer position. Blank lines, full-line comments starting with `#`, and
the `UCLA pl 1.0` header are allowed.

```
UCLA pl 1.0
 o0   1234   567 :  N
```

**The orientation field may be omitted; if present it must be `N`.** Rotation,
mirroring, or flipping cells is forbidden. The `/FIXED` marker is optional for
a terminal in the output. Use `/FIXED` only for terminals and supply at most
one orientation per object.

## How you are scored

1. **Legal first.** Every object placed exactly once; every movable cell inside
   the placement area (within the x-range of every row it spans and within the
   vertical extent of the rows); bottom and top aligned with row boundaries;
   zero positive-area overlaps with movable cells or fixed terminals; fixed
   terminals unchanged; `N` orientation only. Any legality violation rejects
   the case.
2. **Bin density target.** A regular bin grid with bin width and height equal
   to `10 * row_height` (120 × 120 when `row_height = 12`, clipped at the chip
   boundary) is overlaid on the placement region. For each bin with positive
   free space `bin_free = bin_cap - bin_fixed_usage`, its utilization is
   `bin_movable_usage / bin_free`. Bins exceeding `density_target` contribute
   `bin_movable_usage - density_target * bin_free` to `total_overflow_amount`,
   from which the supplied script computes:

   $$s = \frac{\text{total\_overflow\_amount} \times \text{bin\_area} \times \text{density\_target}}{\text{total\_movable\_area} \times 400}, \qquad \text{scaled\_overflow\_per\_bin} = s^2$$

   Zero violating bins yields `scaled_overflow_per_bin = 0.0`.
3. **Density-scaled HPWL.** Compute standard net HPWL (sum over all nets of
   `(max x - min x) + (max y - min y)` using center-relative pin offsets) and
   apply the supplied penalty:

   $$\text{scaled\_hpwl} = \text{HPWL} \times \left(1 + \frac{\text{scaled\_overflow\_per\_bin}}{100}\right)$$

   Development feedback reports `scaled_hpwl`. The scoring formula adds a CPU-time
   term inside the multiplier. With `t` the solver CPU time and `m` the
   median CPU time on the same design, the cost is

   ```text
   cost = HPWL * (1 + scaled_overflow_per_bin / 100
                    + clamp(0.04 * log2(t / m), -0.1, 0.1))
   ```

For each design, divide the cost by the lowest legal cost on that design.
The lowest mean ratio over the eight designs wins.

## About the tools you are given

Development feedback and final scoring use the supplied Perl scripts
`check_legality.pl`, `hpwl.pl`, and `check_density_target_for_nw1.pl`:

```
perl /devtool/check_legality.pl <nodes> <initial.pl> <your.pl> <scl> <numRows>
perl /devtool/hpwl.pl <nodes> <initial.pl> <your.pl> <nets>
perl /devtool/check_density_target_for_nw1.pl <nodes> <your.pl> <scl> <density_target>
```

When running `check_density_target_for_nw1.pl` directly on development cases,
ensure an empty `transformed.list` exists in your working directory.

`./devscore <submission> [--case adaptec1|adaptec3]` runs your solver with
density target `0.6` and returns the full legality, HPWL, density overflow, and
`scaled_hpwl` verdict. It defaults to `adaptec1`, returns `0` for `VALID`, `1`
for a rejected or failed submission, and `2` when trusted feedback is
unavailable.

## Final execution environment

The judge runs your frozen submission in `/sub` (the working directory,
**read-only**) with only the current case's inputs, also read-only. Write the
answer to the output directory supplied in the arguments; it is writable. Use
that directory or `/tmp` for compilation and scratch. Compile during
development or explicitly put runtime build products in a writable directory.
Locate packaged helper files relative to your executable, never under the
former `/work` path.

The solver time limit is **43,200 seconds** per case (wall time).
At the limit, the solver stops and the case fails even if output exists.
`./devscore` applies the same solver limit.

The solver has **8 GB RAM** and **2 CPUs** per case. The CPU count is a quota: the container still reports the host's processors, so set your thread count explicitly. `./submit` must exit with status 0 and write `output.pl`. A non-zero exit or a missing output file fails the case, even if output was written. An evaluation failure caused by your output fails that case as `INVALID`. An evaluation failure unrelated to your output leaves the case unscored. The final solver runs on the same toolchain as this container (Python 3.11, GCC/G++ 14, Make and Perl, no third-party Python packages). Package what your solver needs. `/devtool/` exists in development only; the final solver has no evaluator scripts.
