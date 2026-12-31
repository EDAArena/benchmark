# Layout net tracing

You are given an integrated-circuit layout as text, plus a rule file that
names a start point and says which layers connect. Find everything that is
electrically connected to the start point and write it out, layer by layer.

## What you are given

### `layout.txt`

Polygons on named layers. A line that is not a polygon starts a layer; every
polygon line after it belongs to that layer until the next layer line.

```
L9
(12090,345680),(12290,345680),(12290,345880),(12090,345880)
(320750,345000),(320950,345000),(320950,345200),(320750,345200)
L4
(265985,127755),(265985,127225), ...
```

- Layer names are letters, digits and underscores. A layer's lines are
  contiguous; layers may appear in any order.
- One polygon per line: its vertices `(x,y)`, comma separated, in
  counter-clockwise order. Coordinates are 32-bit signed integers.
- Every polygon is Manhattan (edges parallel to the axes), with no hole and
  no self-intersection.
- **Polygons on the same layer may overlap or touch each other.** They are
  pieces of one shape, not separate shapes.

### `rule.txt`

```
StartPos
L4 (294664,127872)
Via
L1 L2 L3 L4
```

- `StartPos`: one or two lines `<layer> (x,y)`, the start points. Start
  coordinates are 32-bit signed integers.
- `Via`: one or more lines, each a list of layers. **Consecutive** layers in a
  list are connected: in `L1 L2 L3`, L1 connects to L2 and L2 to L3, and L1
  does not connect directly to L3. A via line lists at least one layer and
  never repeats a layer. Repeated connections across lines count once.
- `Gate` (at most one, only when there are two start points): two layers, the
  first is **Poly**, the second is **AA**.

### Intersecting

Two polygons intersect when they overlap with non-zero area, **or** when
their boundaries share a segment or a single point. Touching at a corner
counts.

## The three kinds of rule

1. **One layer, one start point, one via line naming that layer.**
   The result is everything on that layer that is connected to the start
   point through intersecting polygons.

2. **Several layers, one start point.** The same, extended across layers: a
   polygon also connects to every polygon it intersects on a layer that is
   via-adjacent to its own.

3. **Two start points and a Gate rule.** The first start point `s1` drives
   Poly. Trace the result from the second start point, `s2`.
   A Poly polygon that intersects an AA polygon crosses it completely and
   splits it in two.
   - Trace from `s1` with the via rules only, but with AA treated as cut by
     every Poly that overlaps it. Each cut separates the AA on its two sides
     during this trace. Every Poly polygon it reaches is **HIGH**.
   - Trace from `s2` the same way, except that the part of AA under a HIGH
     Poly conducts and joins the AA on its two sides. AA under any other Poly
     does not conduct.
   - Write everything reached from `s2`, including any polygons also reached
     from `s1`.
   - AA is written **without** the parts that overlap a Poly.

## Program interface

```
./submit -layout <layout.txt> -rule <rule.txt> -output <res.txt>
./submit -thread 8 -layout <layout.txt> -rule <rule.txt> -output <res.txt>
```

Read each flag by name. With the `-thread` flag omitted, use one process and
one thread. With `-thread 8`, use one process and up to eight threads.
The executable must accept both forms.

## Output file

Write a regular file at the output path. Use Linux plain text. For each layer
with a non-empty result, write its name on a line of its own, then one polygon
per line in the layout's coordinate format.

The union of the output polygons on each layer must equal the connected
region on that layer. Repeating a polygon leaves the union unchanged.

Write the file in this form.

- Write exterior vertices counter-clockwise. Write a **hole** as a clockwise
  ring in the same layer.
- Write each pair as `(x,y)` with no space inside the pair. Use 32-bit signed
  integers for the coordinates.
- Write each layer name once. Start every line at the left margin and omit
  blank lines.
- Every layer in the answer must contain at least one polygon with non-zero area.
  A missing or empty answer layer fails the case.

## Scoring

Only differences on answer layers count towards the case's score. Missing
and extra pieces on those layers both count. **Lower is better and 0 is exact.**

The score has three parts for a total of 100 points.

- **Correctness (60 points).** Each of the three hidden rules earns
  `max(0, 20 - differing pieces)` in the eight-thread-mode verdict. A failed
  case earns zero. All three rules must be exact to qualify for performance
  points.
- **Single-thread performance (20 points).** Run one process and one thread
  without `-thread`. Rank eligible submissions by the sum of their three solver
  wall times, taken from process start to exit. Lower is better.
- **Eight-thread performance (20 points).** Use one process and up to eight
  threads with `-thread 8`. Rank eligible submissions by their three solver
  wall times summed in this mode. If all three runs use only one thread, the
  single-thread total supplies the time for this part.

Each performance mode requires exact outputs within its process and thread
limits. The fastest earns 20 points. For N eligible teams, each place
after first earns 20/(N−1) fewer points. The time sum covers reading
inputs, computing results and writing outputs. The checker runs
separately. Reaching the single-thread limit on any hidden rule disqualifies
the submission for all three parts.

## Development feedback

For this task the development inputs exist only read-only under `/devtask`;
`/work/dev` links to `/devtask`. The two public layouts are in `/devtask/small` (67 MB)
and `/devtask/large` (5.4 GB). Each directory contains `layout.txt`,
`rule_q1.txt` through `rule_q3.txt`, and the corresponding
`answer_q1.txt` through `answer_q3.txt`.

```sh
./devscore <submission> [q1|q2|q3] [small|large] [--threads 1|8]
/devtool/checker -ans /devtask/small/answer_q1.txt -res your_result.txt
```

Development feedback and final scoring use `AnswerChecker` for every case.
The development judge program is available at `/devjudge/judge.py`.
`/devtool/checker` runs `AnswerChecker` directly on an existing file.
Use `./devscore` for the task verdict.

Without optional arguments, `devscore` runs all three small-layout rules
in eight-thread mode. Use `--threads 1` to exercise the single-thread
invocation. Both use the development container's CPU allocation.
It reports the difference count and the per-layer comparison. The script
exits 0 when every selected result is exact. It exits 1 after a run with
differences, which can still count in final scoring.

`./devscore` waits for the verdict.
An unfinished check gives `NO VERDICT` in development.
The development container has 32 GiB RAM.

## Final execution environment

The judge runs your frozen submission in `/sub` (the working directory,
**read-only**) with only the current case's inputs, also read-only. Write the
answer to the output path supplied in the arguments; its parent is writable.
Use that writable output directory or `/tmp` for compilation and scratch.
Compile during development or explicitly put
runtime build products in a writable directory. Locate packaged helper files
relative to your executable, never under the former `/work` path.

The solver time limit is **43,200 seconds** per case (wall time).
This applies to each run on a public rule and to the eight-thread run on a hidden rule.
The single-thread time limit is **28,800 seconds** per hidden rule (wall time).
At the limit, the solver stops and the case fails even if output exists.
`./devscore` applies the same solver limit.

Each hidden rule runs against the same frozen submission in two separate
containers. The single-thread invocation has **1 CPU core**. The eight-thread
invocation has **8 CPU cores**. Process and thread observations accompany both
verdicts. Each solver invocation has **128 GiB RAM**.
`./submit` must exit with status 0 and write the output file.
An evaluation failure caused by your output
fails that case as `INVALID`. An evaluation failure unrelated to your output
leaves the case unscored.

The final solver runs on the same toolchain as this container (Python 3.11, GCC/G++ 14, Make and Perl), with NumPy 2.3.1 and Shapely 2.2.0 installed in both environments and no other third-party Python packages. Package what your solver needs beyond NumPy and Shapely.
