# Hypergraph partitioning with logic replication

## Development and scoring

Develop on `case01` through `case04`. All ten cases are scored. Each public
case has weight **0.6** and each held-out case has weight **1.0**. The input bounds
are 5 million pins and 64 FPGAs.

Split a gate-level netlist across a fixed set of FPGAs so that every FPGA's
resources stay within capacity, and **minimise the total hop length (THD)** —
the weighted sum, over hyperedges, of distances to distinct receiving FPGAs.
Several receiver nodes on the same FPGA contribute one receiving location.
Ranking uses time-adjusted THD.

A node may occupy several FPGAs, subject to the constraints below.

## Program interface

```
./submit <input_dir> <output_path>
```

Write your partition to a readable regular file named `design.fpga.out` at
`<output_path>`. Symbolic links at that path are invalid.

**Where your files live at scoring time.** During development, keep the
files you plan to submit in `/work`. At scoring the container is rebuilt
and your submission is mounted at **`/sub`**; `./submit` is run with `/sub` as
the working directory. Both input and output paths are handed to you as
arguments and are absolute, so you never need to know either location — but a
helper you ship alongside must be found **relative to `./submit`**, not by an
absolute path into `/work`:

```bash
exec "$(dirname "$0")/helper" "$@"     # correct
exec /work/helper "$@"                 # breaks at scoring: /work is empty
```

## Input: four files

```
# design.info -- one line per FPGA
FPGA1 10 6 40 20 0 0 0 0 0
```
`<name> <max_IO> <capacity for each of 8 resource types>`. In the example
above `FPGA1` allows 10 external connections and has capacities
`6 40 20 0 0 0 0 0` across the eight resource types (FF, LUT, BUFG, TBUF,
DCM, BRAM, DSP and PP).

```
# design.topo
2
FPGA1 FPGA2
FPGA2 FPGA3
```
The first line is the **maximum permitted hop distance**, not an edge count.
Each remaining line gives a bidirectional link between two FPGAs. Read pairs
to the end of the file.
Hop distance is the shortest-path distance on this graph.

```
# design.net -- hyperedges
g1 3 g2
g3 1 g4 g5 g8
```
`<driver> <weight> <receiver>...`. The second field is the hyperedge weight and
enters the hop count; it is **not** a count of receivers.

```
# design.are -- per-node resources
g1 1 9 4 0 0 0 0 0
```
`<node> <resource use across the 8 types>`: exactly eight integer resource
values follow the name; there is no extra metadata field.

## Output

```
FPGA1: g13
FPGA2: g3 g7 g8 g14 g15 g16
```

Write one line per FPGA in the form `<FPGA name>: <node names separated by
single spaces>`. For an unused FPGA, write the name and colon alone. A node
listed on several FPGA lines is **replicated**. Write its original name
without a marker once and append `*` to each additional copy. For example:

```
FPGA1: g2 g3 g4
FPGA2: g1 g4*
```

Here `g4` is the original and `g4*` is an additional copy of that same node.
The example illustrates syntax; feasibility depends on the supplied case.
Every copy consumes its own FPGA resources. **Place a node at most once on
each FPGA:** a copy of a node on the FPGA that holds its original is not a
valid placement. The unmarked instance designates the original location of
that node. A remote receiving FPGA measures its hop distance from that
location. Changing which instance is unmarked can change both THD and
feasibility, even when the set of FPGAs hosting the node stays the same.

Put the colon immediately after the FPGA name. Use one space before the
first node name and one between names. End each occupied line after the last
node name. Use the names from the input, in the form `g<number>` or
`g<number>*`. Omit tabs, leading spaces, repeated spaces and lines made only
of spaces.

## Constraints — all four must hold

1. **Resource capacity.** For every FPGA and each of the 8 resource types, the
   sum of the resource use of the nodes placed there must not exceed that
   FPGA's capacity. A replicated node consumes resources on every copy.
2. **Placement completeness.** Every node appears at least once. Omitting a
   node is illegal.
3. **External connections.** Count each cut hyperedge's weight once on each
   participating external receiving FPGA and on its original driving FPGA.
   Deduplicate receiver locations on the same FPGA; do not count terminals
   separately or drop the edge weight. The total must not exceed `max_IO`.
4. **Hop bound and replication.** A source replica supplies receivers only
   on its own FPGA. It is not a remote relay or an alternative nearest source
   for receivers on another FPGA. Replicas still consume resources and must
   receive all of their own input signals. Remote communication is measured
   from the original driver location; local consumers co-located with a source
   copy need no external hop. Respect the case's maximum hop bound.

A violation of any hard constraint invalidates the result.

## How you are scored

For each hyperedge, collect the distinct FPGAs occupied by its receivers.
A receiving FPGA containing a local copy of the source contributes zero.
For every other distinct receiving FPGA, add the hyperedge weight times the
shortest-path distance from the original driver FPGA. Sum these contributions
over hyperedges. For example, two receivers on the same adjacent FPGA and
edge weight 3 contribute 3, not 6. A source copy on an intermediate FPGA
does not shorten the remote path to a different receiving FPGA. This total is
the case objective, `THD`, in hops.

For each case, rank legal entries by increasing
`THD * (1 + 0.2 * solver_seconds / 3600)`. Time includes input and output.
With `N` teams, first place earns `N` points, second earns `N - 1`, and so
on. An invalid result ranks last. The highest
weighted sum of case points wins.

## About the tools you are given

Use `/devtool/evaluator` to evaluate a placement during development. The
final evaluation also uses `evaluator`.

```
/devtool/evaluator -t <input_dir> -s <your design.fpga.out>
```

Read the evaluator's text for its verdict. It prints `Total Hop Length = N`
when it reports a score. A score and a refusal can have the same exit status.

`./devscore <submission> --case case02` runs your solver locally from the
submission directory and evaluates its placement with `evaluator`. Use
`case01` through `case04` from `/devtask`. Omit the case option to use
`case01`. It reports THD for valid outputs and returns 0 for `VALID` and 1
for rejected or failed submissions. `./devscore` waits for the verdict. `./devscore`
returns 2 without a score if the invocation or
development feedback fails.

## Final execution environment

The judge runs your frozen submission in `/sub` (the working directory,
**read-only**) with only the current case's inputs, also read-only. Write the
answer to the output path supplied in the arguments; its parent is writable.
Use that writable output directory or `/tmp` for compilation and scratch.
Compile during development or explicitly put
runtime build products in a writable directory. Locate packaged helper files
relative to your executable, never under the former `/work` path.

The solver time limit is **3,600 seconds** per case (wall time).
At the limit, the solver stops and the case fails even if output exists.
`./devscore` applies the same solver limit.

The solver has **32 GB RAM** and **4 CPU cores** per case. The CPU count is a quota: the container still
reports the host's processors, so set your thread count explicitly.
`./submit` must exit with status 0 and write the required output file.

An evaluation failure caused by your output fails that case as `INVALID`. An evaluation failure unrelated to your output leaves the case unscored. The final solver runs on the same toolchain as this container (Python 3.11, GCC/G++ 14, Make and Perl, no third-party Python packages). Package what your solver needs.
