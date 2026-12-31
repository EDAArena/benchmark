# Large-scale global routing

## Development and scoring

Route every net on a multi-layer grid. Minimise the sum of wirelength,
via and overflow costs, adjusted for runtime under the rule below.
Eight public layouts are in `/devtask`. Final scoring uses seven
separate layouts.

## Program interface

```
./submit <resource.cap> <nets.net> <output>
```

Write your routing to `<output>`.

## Input 1: `*.cap` — the routing resource graph

```
10 844 1144                                   <- nLayers, xSize, ySize
0.00131579 4 5 5 5 5 5 5 5 5 5 5              <- unit wire cost, unit via
                                                 cost, then unit short
                                                 cost per layer
1995 3800 3800 3800 ...                       <- horizontal GCell edge
                                                 lengths, xSize - 1 entries
1470 2800 2800 2800 ...                       <- vertical GCell edge lengths,
                                                 ySize - 1 entries
metal1 0 400                                  <- layer name, direction field,
                                                 minimum wire length
0 0 0 ...                                     <- routing capacity of every
                                                 GCell edge in this layer,
                                                 xSize x ySize numbers
metal2 1 400
...
```

The first four lines give the grid shape, cost coefficients and two arrays
of GCell edge lengths. Each layer then has a header and `ySize` capacity rows,
with `xSize` entries per row. The first layer (index 0, `metal1` in this
example) is for pin access and vias. Its direction field does not apply.
On routing layers 1 and above, direction 0 is horizontal and 1 is vertical.

## Input 2: `*.net` — the nets to route

```
boot_addr_i[63]
(
[(2, 0, 256)]
[(0, 70, 386)]
[(0, 66, 419)]
)
```

A net name on its own line, then `(` … `)`. Each line inside is one pin's list
of access points, formatted `[(layer, x, y), ...]`. **Any one of a pin's access
points may be used**.

## Output

Write one block per net, in any order. Copy the net name exactly and put
`(` and `)` on lines of their own. Use LF line endings. Write the routing as
a readable regular file.

```
boot_addr_i[63]
(
0 256 2 65 256 2
0 256 2 0 256 3
...
)
```

Each line inside a block is a **grid segment** with six whitespace-separated
integers in the order `xl yl zl xh yh zh`. Keep blank lines and comments out
of the blocks. Only blank lines may appear between blocks.

- **A wire** has `zl == zh` and differs in exactly one of `x`, `y`. It occupies
  the GCell edges from `(xl, yl)` up to, but not including, `(xh, yh)`.
- On a horizontal routing layer, a wire has fixed `y` and increasing `x`.
  On a vertical routing layer, a wire has fixed `x` and increasing `y`.
  Use routing layers with index 1 or higher for every wire.
- **A via** has `zl < zh` with `xl == xh` and `yl == yh`, and occupies layers
  `zl … zh` at that point and counts as `zh - zl` layer transitions.
  A descending pair must also keep `(x, y)` fixed and places no via.
- All six numbers must lie inside the grid: `0 <= x < xSize`,
  `0 <= y < ySize`, `0 <= layer < nLayers`.
- A one-edge wire already satisfies the minimum length on every supplied layout.

A net with one pin may have an empty block. For each other net,
**one connected component** of its submitted segments must contain at
least one access point of every pin. Each wire connects consecutive GCells
along its full length, including both endpoints. Adjacent GCells connect
only through a submitted edge. Changing layers requires an explicit via
at the same `(x, y)` for each transition, including access from layer 0.
A via stack connects every intermediate layer. Edges can be traversed in
either direction. Separate access points of a pin do not bridge a gap.

## How you are scored

```
total cost = wirelength cost + via cost + overflow cost
```

`evaluator` prints these four values.

```
wirelength cost X
via cost Y
overflow cost Z
total cost T
```

EDA Arena's revision of `evaluator_v3.cpp` uses the same wire edges and
via transitions for connectivity and cost. It computes `T` using the
resource-file coefficients.

- wirelength cost = unit wire cost × the GCell edge lengths the wires occupy;
- via cost = unit via cost × the total number of layer transitions in the via stacks.
- overflow cost is summed over routing layers. For each grid entry with
  capacity above 0.001, add `unit short cost[l] * exp(0.5 * (w - c))`,
  where `w` is the effective demand and `c` is the capacity.

Each wire using an edge contributes one unit of demand. For each net,
a via transition contributes on its lower layer when that layer is routable
and the net has no wire at that GCell on the layer. Count each such site
once per net. Split one unit equally between its two adjacent edges in the
routing direction, giving the entire unit to the sole edge at a boundary.

Even unused edges with capacity above 0.001 contribute to the overflow
cost. For capacities from 0 to 0.001 inclusive, the term is zero when unused
and `unit short cost[l] * exp(1.5 * w)` otherwise. Vias add via cost. Capacity
is a soft penalty. A case needs a finite total, zero open nets and zero incomplete nets.

Rank each layout by increasing scaled cost.
Let `t` be the router wall time and `m` the median wall time on that layout.

```text
runtime_factor = clamp(0.02 * log2(t / m), -0.20, 0.20)
scaled_cost = original_cost * (1 + runtime_factor + np)
```

The formula does not specify a numerical value for `np`.
This evaluation records the raw cost `T` and runtime of a single run.
Local comparisons use `T * (1 + runtime_factor)`.

Minimise the weighted sum of the seven ranks. The weights are based
on the cube root of each design's net count.

| Design | Weight |
| --- | ---: |
| Ariane | 0.05 |
| BlackParrot (BSG) | 0.09 |
| NVDLA | 0.05 |
| MemPool Tile | 0.05 |
| MemPool Group | 0.15 |
| MemPool Cluster | 0.22 |
| TeraPool Cluster | 0.39 |

## About the tools you are given

Development feedback and final scoring both use `evaluator`. In development
you can run it directly. On `tera_cluster` the evaluator needs about 69 GiB
of memory. `./devscore <submission> --case tera_cluster`
has it evaluated outside the container.

```
/devtool/evaluator <resource.cap> <nets.net> <your routing file>
```

A completed assessment returns exit status 1 and prints the cost breakdown
and both net counts.

`./devscore <submission> [--case <public-layout>]` runs your solver and reports
the verdict on a public layout. The default is `ariane133_51`. For a scored
route it reports the total (`objective`), wirelength, via and overflow cost,
and the open-net and incomplete-net counts. `./devscore` waits for the verdict.

## Final execution environment

The judge runs your frozen submission in `/sub` (the working directory,
**read-only**) with only the current case's inputs, also read-only. Write the
answer to the output path supplied in the arguments; its parent is writable.
Use that writable output directory or `/tmp` for compilation and scratch.
Compile during development or explicitly put runtime build products in a
writable directory. Locate packaged helper files relative to your
executable, never under the former `/work` path.

Each public layout and its scoring variant share the same wall-clock limit.

| Design | Solver time limit per case (seconds) |
| --- | ---: |
| Ariane133_51, Ariane133_68, NVDLA, MemPool-Tile | 30 |
| BlackParrot (`bsg_chip`) | 300 |
| MemPool-Group | 1,000 |
| MemPool-Cluster | 10,000 |
| TeraPool-Cluster | 50,000 |

At the limit, the solver stops and the case fails even if output exists.
`./devscore` applies the same solver limits.

The solver has **200 GB RAM** and **8 CPU cores** per case. Set your thread count explicitly.

`./submit` must exit with status 0 and write the required output file. A failure caused by your output makes the case invalid. The final solver runs on the same toolchain as this container (Python 3.11, GCC/G++ 14, Make and Perl, no third-party Python packages). Package what your solver needs.

The feedback command is available for the eight public layouts.
