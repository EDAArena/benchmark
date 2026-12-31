# System-level FPGA routing with time-division multiplexing

## Development and scoring

Use `synopsys01` through `synopsys06` for development. A small worked example
is also provided in `dev/SampleInput.txt` and `dev/SampleOutput.txt` (with
maximum net-group TDM ratio `8`).

Final scoring uses the six public cases and three held-out cases.
Route every two-pin and multi-pin net across the inter-FPGA graph and assign a valid even
TDM ratio to each net-edge usage. **Minimise the maximum total TDM ratio over
all net groups** with the runtime factor below. **Lower is
better.**

| Case | FPGAs ($N_f$) | Edges ($N_e$) | Nets ($N_w$) | Net groups ($N_g$) | Split |
| --- | ---: | ---: | ---: | ---: | --- |
| `synopsys01` | 43 | 214 | 68,456 | 40,552 | public |
| `synopsys02` | 56 | 157 | 35,155 | 56,308 | public |
| `synopsys03` | 114 | 350 | 302,956 | 334,652 | public |
| `synopsys04` | 229 | 1,087 | 551,956 | 464,867 | public |
| `synopsys05` | 301 | 2,153 | 881,480 | 879,145 | public |
| `synopsys06` | 410 | 1,852 | 785,539 | 910,739 | public |

## Program interface

```
./submit <input> <output>
```

Write your routing and TDM assignment to `<output>`.

## Input

The input file consists of four consecutive sections, with 0-based IDs:

1. **Header** (1 line): `<Nf> <Ne> <Nw> <Ng>` — total FPGAs, total inter-FPGA
   edges, total nets, and total net groups.
2. **FPGA connections** ($N_e$ lines, edge IDs `0` to `Ne - 1`): each line
   `<u v>` connects FPGA `u` and FPGA `v` (`0 <= u < v < Nf`). Edges are
   undirected and carry capacity `1` (shared by both directions). The FPGA
   graph is connected.
3. **Nets** ($N_w$ lines, net IDs `0` to `Nw - 1`): each line
   `<src> <dst_1> [<dst_2> ...]` lists the source FPGA followed by one or more
   target FPGAs.
4. **Net groups** ($N_g$ lines, group IDs `0` to `Ng - 1`): each line lists the
   space-separated net IDs belonging to that group. A net may belong to zero,
   one, or multiple groups.

The complete sample input is in `dev/SampleInput.txt`.

## Output

Output one block per net in strict net-ID order `0, 1, ..., Nw - 1`:

```
<edge_count>
<edge_id_1> <tdm_ratio_1>
<edge_id_2> <tdm_ratio_2>
...
```

- `<edge_count>` is the number of inter-FPGA edges used by this net.
- Each of the following `<edge_count>` lines gives `<edge_id>` (`0 <= edge_id < Ne`)
  and `<tdm_ratio>` assigned to this net on that edge.
- Use ASCII whitespace to separate integers and put each record on its own
  line. Only whitespace may follow the last net block.

Example (`dev/SampleOutput.txt`):

```
1
0 2
1
4 2
1
9 2
3
1 2
8 2
9 4
2
9 4
10 2
```

## Hard constraints

Violating any rule makes the case invalid:

1. **All nets present in order.** Output exactly $N_w$ net blocks, in net-ID
   order `0` through `Nw - 1`, with valid edge IDs `0 <= edge_id < Ne`.
2. **Connectivity.** For every net, its listed edges must connect the source
   FPGA and all target FPGAs in the same component. List each edge at most
   once per net, including the shared paths to multiple pins.
   Extra edges count toward capacity and cost.
3. **Even TDM ratios.** Every `<tdm_ratio>` must be a positive even integer
   (`>= 2`, and `<= 4294967296`).
4. **Edge TDM capacity.** For every inter-FPGA edge $e$, the reciprocals of the
   TDM ratios of all signals crossing $e$ (in either direction) must satisfy
   exact rational inequality:

   $$\sum_{n \text{ using } e} \frac{1}{\text{TDM}(n, e)} \le 1$$

## How you are scored

For each net $n$, its total TDM ratio is the sum of the TDM ratios assigned to
its edges:

$$\text{TDM}(n) = \sum_{e \in \text{route}(n)} \text{TDM}(n, e)$$

For each net group $g$, its total TDM ratio is the sum of $\text{TDM}(n)$ over
all nets $n \in g$. The case objective is the maximum over all net groups:

$$\text{max\_group\_tdm} = \max_{g} \sum_{n \in g} \text{TDM}(n)$$

**Lower is better.** On `dev/SampleInput.txt` with `dev/SampleOutput.txt`, the
net totals are `2, 2, 2, 8, 6`, the group totals are `6, 8, 6`, and the case
objective is `8`.

In the scoring formula, each legal case combines quality and wall-clock
solver time $t$:

$$\text{timed\_score} = \text{max\_group\_tdm} \times \left(1 + 0.01 \log_2 \frac{t}{\text{median\_}t}\right)$$

`median_t` is the median solver runtime across teams on the same case.
Rank teams by increasing arithmetic mean of the nine timed
scores. Development feedback reports the maximum group TDM ratio.

## About the tools you are given

`evaluater_V3` checks connectivity, TDM ratios, exact rational edge capacity,
and computes `max_group_tdm`. In development you can run it directly:

```
/devtool/evaluater_V3 <input> <your output>
```

A valid solution prints:

```
No error, maximum total TDM ratio of all net groups is: 8
```

Note that `evaluater_V3` exits with status `0` even when it prints an `Error!`
diagnostic.

`./devscore <submission> [--case synopsys01|synopsys02|synopsys03|synopsys04|synopsys05|synopsys06]`
runs your solver from the directory containing its executable and uses
`evaluater_V3` for feedback. It defaults to `synopsys01` and returns a verdict.
`./devscore` waits for the verdict.

## Final execution environment

The judge runs your frozen submission in `/sub` (the working directory,
**read-only**) with only the current case's input, also read-only. Write the
answer as a readable regular file at the output path supplied in the arguments.
Its parent is writable. Use that writable output directory or `/tmp` for
compilation and scratch. Compile during development or explicitly put runtime
build products in a writable directory. Locate packaged helper files relative
to your executable, never under the former `/work` path.

The solver time limit is **14,400 seconds** per case (wall time).
At the limit, the solver stops and the case fails even if output exists.
`./devscore` applies the same solver limit.

The solver has **128 GiB RAM** and **8 CPU cores** per case. The CPU count is a quota: the container still reports the host's processors, so set your thread count explicitly. `./submit` must exit with status 0 and write the required output file. An evaluation failure caused by your output fails that case as `INVALID`. An evaluation failure unrelated to your output leaves the case unscored. The final solver runs on the same toolchain as this container (Python 3.11, GCC/G++ 14, Make and Perl, no third-party Python packages). Package what your solver needs. `/devtool/evaluater_V3` exists in development only; the final solver has no evaluator.

## Format reference

`dev/FORMAT_OFFICIAL.txt` contains the input and output format reference.
