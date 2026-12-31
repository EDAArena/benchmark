# Multi-FPGA System Routing with Network Reconfiguration

## Development and scoring

The four development cases (`case01` through `case04`) each have weight
**0.6**. The six held-out cases each have weight **1.0**. On each case,
rank entries by increasing cost. With `N` teams, first place earns `N`
points, second earns `N - 1`, and so on. An invalid result ranks last. A submission
that fails a case earns 1 point for that
case. The highest weighted total over all ten cases wins.

## Problem

Given a partitioned logical netlist and a multi-FPGA platform topology,
route each net from its source FPGA to every distinct sink FPGA using the
physical interconnect. The channel counts are subject to the reconfiguration
constraints. Minimise the **maximum path delay**.

The scored objective is `max_delay`: the largest `D(ni)` over all nets.
Lower is better. The scored per-case cost is
`max_delay * (1 + 0.2 * solver_seconds / 3600)`. Solver time includes reading
inputs and writing outputs.

- The topology is a weighted undirected graph `G=(V,E)`. Each vertex is an
  FPGA and `w(Fp,Fq)` is the number of time-division multiplexed (TDM)
  physical channels between two FPGAs.
- Each net `ni` has a source `si` and sinks `tij`. `Pij` is the sequence of
  FPGAs from `si` to `tij`.
- Each hop costs `β + α·r(p,q)`, with `β = 30` and `α = 0.7`. Let `Npq`
  be the distinct nets that use the FPGA pair. For a used pair, the TDM ratio
  is `r(p,q) = 8 * ceil(|Npq| / (8 * w(Fp,Fq)))`, using the channel count
  from the topology used by the routes.
- `D(Pij)` is the sum of hop delays on the path. `D(ni) = max over j of D(Pij)`.
  The objective is `minimize ( max over i of D(ni) )`.

## Routing and reconfiguration constraints

- Route only between FPGA pairs that have physical channels. Every used
  TDM ratio must be a positive multiple of 8 and at most **512**.
- The sum of an FPGA's outgoing physical channels must stay within its
  `Max_IO` in `design.info`.
- In the initial and revised adjacency matrices, use the upper triangle
  to count each undirected edge once. The sum of absolute channel-count
  changes must be at most **30%** of the initial physical channel count.
  Both additions and removals count toward the budget. A pair whose entry
  is 0 may be given channels; the addition counts against the same budget.

## Input files

| File | Format |
| --- | --- |
| `design.info` | One FPGA per line, `<FPGA_name> <max_io>`. |
| `design.topo` | Square, symmetric adjacency matrix. Each row is `<FPGA_name>: <c>,<c>,...`. The i-th entry counts channels to the i-th FPGA in `design.info`. Zero denotes no direct connection. |
| `design.net` | One net per line, `<source_node> <weight> <sink> <sink> ...`. The first column is the source node. The second column is always 1 in these inputs. A net needs paths only to sink FPGAs other than its source FPGA; a net whose terminals all lie on one FPGA needs no entry. |
| `design.fpga.out` | One FPGA per line, `<FPGA_name>: <node> <node> ...`, mapping each logical node to an FPGA. |

## Output

Write `design.route.out` in the output directory.

```text
[net <net_index>]
[<fpga_index>,<fpga_index>,...] [<delay>]
[<fpga_index>,<fpga_index>,...] [<delay>]

```

The net index is the **1-based line number** in `design.net`. Use FPGA
indices from 1 through the number of FPGAs in `design.info`, so write F1 as
1. Give a path to each remote sink FPGA. Each path of two or more FPGA
indices starts at the net's source FPGA and ends at one of its sink
FPGAs. A single-node path has no effect.

Write a numeric delay field on every path line. The field is informational.
The objective uses the path delay defined above. Save the file as plain UTF-8
text without a byte-order mark, using the format shown. In each net header,
put the closing `]` immediately after the net index. Begin each path with
a bracketed FPGA sequence. Write each path under its net header. If you
repeat a net header, include every earlier multi-FPGA path for that net in
its final block. Net blocks may appear in any order. To list the critical
nets first, sort them by their maximum path delay. Within a net, list the
paths by decreasing delay.

If you reconfigure the network, write the **complete revised topology** as
`design.newtopo` in the same directory. Use the format of `design.topo`.
List one row per FPGA in `design.info` order, with its name and comma-separated
nonnegative integer channel counts. The matrix must be symmetric with a zero
diagonal. Route using the revised topology when you provide one. Otherwise
route using the initial topology. The initial topology is connected, meets
every FPGA's channel limit in `design.info`, and can be routed as it is
within the TDM limit.

Use a readable regular file for each result you provide.

**Where your files live at scoring time.** During development you run in
`/work` and everything you write is there. At scoring the container is rebuilt
and your submission is mounted at **`/sub`**; `./submit` is run with `/sub` as
the working directory. Both input and output paths are handed to you as
arguments and are absolute, so you never need to know either location — but a
helper you ship alongside must be found **relative to `./submit`**, not by an
absolute path into `/work`:

```bash
exec "$(dirname "$0")/helper" "$@"     # correct
exec /work/helper "$@"                 # breaks at scoring: /work is empty
```

## Evaluation

```bash
./submit <input_directory> <output_directory>
```

Write the required `design.route.out` and, when applicable, the optional
`design.newtopo` under `<output_directory>`. Development feedback and final
scoring use `checker`.

## Development feedback

Run `./devscore <submission_directory_or_executable> --case case02` for a
verdict, available diagnostics, and the maximum delay for a valid route.
Public inputs are at `/devtask/case01` through `/devtask/case04`. The default
is `case01`. Development runs your solver in its own directory within your
development session.

`./devscore` waits for the verdict.

## Development environment

The development working directory is `/work`.
Its tools are those of the final solver (see Final execution environment).

## Final execution environment

The judge runs your frozen submission in `/sub` (the working directory,
**read-only**) with only the current case's inputs, also read-only. Write the
answer to the output directory supplied in the arguments; it is writable.
Use that directory or `/tmp` for compilation and scratch.
Compile during development or explicitly put
runtime build products in a writable directory. Locate packaged helper files
relative to your executable, never under the former `/work` path.

The solver time limit is **3,600 seconds** per case (wall time).
At the limit, the solver stops and the case fails even if output exists.
`./devscore` applies the same solver limit.

The solver has **32 GB RAM** and **1 CPU** per case. The CPU count is a quota: the container still reports
the host's processors, so set your thread count explicitly. Use a single thread.
`./submit` must exit with status 0 and write the required output file. An evaluation
failure caused by your output fails that case as `INVALID`. Final scoring requires a
rerun if the evaluation fails for a reason unrelated to your output.
The final solver runs on the same toolchain as this container (Python 3.11, GCC/G++ 14, Make and Perl, no third-party Python packages). The checkers are available only during development. Package what your solver needs.
