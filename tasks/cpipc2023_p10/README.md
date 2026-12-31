# Very-large-scale layout pattern matching

## Development and scoring

Develop with the two public layouts (`small.txt` 23.5 MB and `large.txt` 512.3
MB), three pattern template libraries (`lib1.txt`, `lib2.txt`, `lib3.txt`),
twelve public reference answers, and the supplied `pmJudge.py` verifier.

The six final runs use a held-out layout and three pattern libraries, each
with both `-with_rot_mir N` and `-with_rot_mir Y`. Locate all matches and
report their marker rectangles.

## Program interface

```
./submit -layout <layout.txt> -lib <lib.txt> -with_rot_mir <Y|N> -thread 8 -output <res.txt>
./submit -layout <layout.txt> -lib <lib.txt> -with_rot_mir <Y|N> -thread 1 -output <res.txt>
```

Support `-layout`, `-lib`, `-with_rot_mir` (`Y` or `N`), optional `-thread <n>`,
and `-output` in any standard flag order, and write the matched marker
rectangles to `<res.txt>`.

## Input formats

### 1. Layout file (`<layout.txt>`)

One axis-aligned Manhattan polygon per line, listing its vertices in
counter-clockwise order as `(x1,y1),(x2,y2),...`:

```
(280,418385),(580,418385),(580,419560),(280,419560)
(290,304745),(920,304745),(920,305415),(290,305415)
```

### 2. Template library file (`<lib.txt>`)

Contains two sections (`pattern:` followed by `marker:`):

```
pattern:
(295,1037),(635,1037),(635,2010),(295,2010)
(865,1037),(1195,1037),(1195,1837),(865,1837)
[(835,1037),(1195,1037),(1195,1837),(835,1837)]
marker:
(0,0),(2154,0),(2154,2010),(0,2010)
```

- Every template has **exactly one** rectangular `marker:` region, and all
  template polygon edges lie inside or on the boundary of `marker`.
- **Boundary semantics:** Matching inspects **only** the layout geometry inside
  the placed `marker` rectangle (layout polygons extending outside `marker`
  whose clipped interior inside `marker` matches a template polygon whose edge
  touches the `marker` boundary are valid matches). Conversely, no extra layout
  polygon shapes may intrude into the `marker` interior where the template is
  empty.
- **Fuzzy edge-tolerance lines (`[...]`):** If a polygon line in `pattern:` is
  enclosed in square brackets `[(x1,y1),...]`, it pairs with the **immediately
  preceding** polygon line to define a variable-edge polygon. Compare
  corresponding edges of the two descriptions. Each varying edge may lie
  anywhere in the closed interval between its two positions. Preserve the
  fixed edges and the vertex order.
- **Rotation and mirroring (`-with_rot_mir`):**
  - `N`: exact translation only.
  - `Y`: match across all **8 dihedral symmetries** (rotations by `0°`, `90°`,
    `180°`, `270°` and horizontal/vertical mirror reflections).

## Output format (`<res.txt>`)

Write one matched `marker` rectangle per line with its **4 vertices in
counter-clockwise order** `(x1,y1),(x2,y2),(x3,y3),(x4,y4)` (cyclic shifts of
the 4 counter-clockwise vertices are canonicalized to the bottom-left vertex by
`pmJudge.py`; clockwise or self-crossing vertex orders are rejected as wrong):

```
(275340,50522),(277197,50522),(277197,52342),(275340,52342)
(371340,486752),(373197,486752),(373197,488572),(371340,488572)
```

Use nonnegative integer coordinates. Clockwise, degenerate, crossing or
duplicate rectangles invalidate the submission. An empty file predicts
zero matches. Each occurrence is counted once even if several transformations
produce the same marker.

## How you are scored

`pmJudge.py` compares the marker rectangles in `<res.txt>` with the
reference set. Each extra or missing marker contributes one to `diff_markers`.

- **Correctness, 60 points.** Sum `max(0, 10 - diff_markers)` over the six runs.
- **Speed, 30 points.** For each exact result, rank single-process,
  single-thread times from shortest to longest. First place earns 5 points,
  decreasing by `5 / (N - 1)` per place among the `N` eligible teams.
- **Parallel efficiency, 10 points.** This requires 60 correctness points,
  identical outputs from the single-thread and parallel runs and eight-thread
  parallel efficiency
  `E = time_1 / (8 * time_8)` satisfying `0.6 < E <= 1`. Rank eligible
  teams by decreasing efficiency. First place earns 10 points, decreasing
  by `10 / (N - 1)` per place among the `N` eligible teams.

Each case runs twice on the same submission. Use a single process and one
thread for `-thread 1`, and up to eight threads for `-thread 8`. Both runs
are checked. The eight-thread run supplies the correctness result. Speed
requires exact results in both modes on that case and a measured single-process,
single-thread run. Parallel efficiency requires byte-identical result files
and eight observed concurrent threads in the parallel run on all six cases.
The local calculation uses the sum of the six wall times in each mode for
`time_1` and `time_8`. Equal measurements share a rank with skipped places.
A sole eligible entry earns the full points for that ranking.

## Development feedback

`./devscore <submission> [--case <dev_case_id>] [--threads 1|8]` runs your
solver with the requested thread count (default 8) on one of the
12 public cases (defaulting to `small_lib1_exact`, e.g. `small_lib3_rot_mir` or
`large_lib2_rot_mir`) and runs `pmJudge.py` against the public reference answer.

## Final execution environment

The judge runs your frozen submission in `/sub` (the working directory,
**read-only**) with only the current case's `<layout.txt>` and `<lib.txt>`, also
read-only. Write `<res.txt>` as a readable regular file at the `-output` path
supplied in the arguments; its parent is writable. Use that directory or `/tmp`
for compilation and scratch. Locate packaged helper files relative to your
executable, never under `/work`.

The solver time limit is **43,200 seconds** per case (wall time).
The serial and parallel runs each get this full allowance.
At the limit, the solver stops and the case fails even if output exists.
`./devscore` applies the same solver limit.

Each solver invocation has **128 GiB RAM**. The solver has **8 CPU cores**
for the parallel run and **1 CPU core** for the serial run.
The CPU count is a quota: set your thread count explicitly
from `-thread`. `./submit` must exit with status 0 and write `<res.txt>`. A
non-zero exit or a missing output file fails the case.
The final solver runs on the
same toolchain as this container (Python 3.11, GCC/G++ 14, Make and Perl, no
third-party Python packages).
