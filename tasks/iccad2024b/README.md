# Power and timing optimisation using multibit flip-flops

## Development and scoring

Develop on the preliminary sample and three public designs. The placement
and library-cell assignments of the flip-flops determine the cost. Banking
combines bits into a multibit flip-flop. Debanking splits them across
smaller cells. Preserve the function of the netlist and placement legality.
Combinational gates must stay fixed. Minimise the weighted total of the
time-adjusted costs below.

The task prohibits computing results in advance to gain a runtime
advantage.

## Program interface

```
./submit <testcase> <output>
```

Write your result to `<output>`. The benchmark names it **`banked.out`**.

## Input

The testcase is a text file. Coordinates, widths, heights and pin offsets
use the same placement units. `DieSize` gives the lower-left and upper-right
corners of the fixed die. The parts you need (values from `testcase1_0614`):

```
Alpha 1
Beta 5
Gamma 5
Lambda 10
DieSize 0 0 1299990 1302000
NumInput 256
Input INPUT1 1253995 0
...
FlipFlop 1 FF1 5610 4200 3
Pin Q 1110 3640
Pin D 1345 400
Pin CLK 1875 980
FlipFlop 2 FF32 5610 8400 5
Pin Q0 90 3080
...
Gate G322 2040 2100 3
Pin OUT1 155 200
...
PlacementRows 15300 16800 510 2100 2489
...
BinWidth 29400
BinHeight 29400
BinMaxUtil 92.93
DisplacementDelay 0.01
QpinDelay FF1 18.052032
TimingSlack C41831 D 11.995196
GatePower FF1 0.019300
```

- `Alpha`/`Beta`/`Gamma`/`Lambda` are the weights: timing, power, area, and the
  per-violated-bin penalty. They are the first four lines and differ a lot
  between cases.
- `FlipFlop <bits> <name> <width> <height> <n pins>` then its `Pin` lines:
  `D`, `Q`, `CLK` for one bit, `D0..` and `Q0..` for several. **The field
  order differs from `Gate`**: `FlipFlop` puts the name at position 3 and
  `Gate` at position 2. Pin coordinates are offsets from the cell's lower-left
  corner.
- `Gate <name> <width> <height> <n pins>` then its `Pin` lines, named `IN…`
  for an input and `OUT…` for an output.
- `PlacementRows <x> <y> <siteWidth> <siteHeight> <numSites>`: a row offers
  `numSites` sites of `siteWidth` starting at `x`, all `siteHeight` tall.
- `BinWidth`, `BinHeight`, `BinMaxUtil`: the density grid (see Constraints).
- `NumInstances` / `Inst` and `NumNets` / `Net` / `Pin`: the initial placement
  (`Inst` gives the lower-left corner) and the netlist. `NumInput` / `Input`
  and `NumOutput` / `Output` give the die pins. A pin may be listed under
  more than one net.

Most designs start with single-bit flip-flops only; one also has two- and
four-bit cells placed. Read each instance's pins from its library cell. The
given placement is not guaranteed to be legal: a few flip-flops may be
off-site or overlap. Place all output flip-flops legally.

## Output

```
CellInst 2
Inst B1 FF2 20 10
Inst B2 FF1 20 0
C1/D map B2/D
C1/Q map B2/Q
C1/CLK map B2/CLK
C2/D map B1/D1
C2/Q map B1/Q1
C2/CLK map B1/CLK
C3/D map B1/D0
C3/Q map B1/Q0
C3/CLK map B1/CLK
```

Input flip-flops `C1`, `C2`, `C3` become two output flip-flops: `B2` holds
`C1`, and the two-bit `B1` holds `C2` and `C3`.

- `CellInst <n>`, then `n` lines of `Inst <name> <libCell> <x> <y>` with the
  lower-left corner.
- Then a **mapping block with no header and no count**, running to end of
  file, with one pin mapping per line:
  `<inputInst>/<pin> map <yourInst>/<pin>`. The input instance is on the left,
  your instance on the right.

Use `CellInst` as the header and give the number of output flip-flops as
a whole number. If you use a decimal point or exponent in the count, the
leading integer and the full number must both equal the count. Use complete
numeric coordinates with integer values on these designs, for example `40`,
`40.0`, `4e1` or `0x28`. List only flip-flop instances and their pin mappings:
the flip-flops of your final design, each holding at least one input bit.
Output flip-flop names must be distinct from one another and from fixed gate
names. You may reuse the name of an input flip-flop.
Use no blank lines.

Map each input D and Q pin exactly once. For each input flip-flop and each
output flip-flop that holds any of its bits, give one mapping between their
CLK pins. Several input CLK pins may map to one output CLK pin when banking
on a common clock net. When debanking, map the same input CLK pin to each
of the corresponding output CLK pins.

## Constraints

A legal placement must satisfy all of these constraints.

1. **All flip-flops inside the die**, lower-left corner on a site of a
   placement row.
2. **No overlap**, between any pair of cells, flip-flops and gates alike.
   Two cells may share an edge or a corner.
3. **Banking and debanking legality** requires preserving every D and Q
   connection without opens or shorts. The D and Q of each input bit land on
   the same output bit. All bits in an output flip-flop share one clock net
   from the input.
4. **Combinational gates may not be moved or changed.**

An output flip-flop may use any library flip-flop cell with at least as many
bits as are mapped into it, including a single-bit cell in place of a
different single-bit cell. A library cell may have unused bits.

**Density is a soft penalty.** The die is tiled from its lower-left corner
with bins of `BinWidth` by `BinHeight`, and a bin that runs past the edge of
the die keeps its full area. A bin's utilisation is the area of every cell
overlapping it, gates and flip-flops (a cell straddling bins is split by
overlap area), divided by the bin area. Each bin above `BinMaxUtil` percent
counts once in `D` and costs `Lambda`.

## How you are scored

```
score = sum over flip-flops of (Alpha*TNS(i) + Beta*Power(i) + Gamma*Area(i))
        + Lambda * D
```

where `D` is the number of bins over the utilisation threshold. For weights
1, 5, 5 and 10, an example cost breakdown is:

```
tns:0 tpower:20 FF area 400 #Violated bin:0
Final score:2100
```

For a launch flip-flop `FF0` and a downstream capture flip-flop `FFN`,
start with the given D-pin slack. Primes indicate the submitted design,
`delta0` is `FF0`'s Q-pin delay, and `L_0Q` and `L_ND` are the lengths of the
affected connections at the launch Q and capture D pins. Each connection
length is the Manhattan distance between its driver and sink pins.
Fixed combinational terms cancel.

```text
S_FFN' = S_FFN + (delta0 - delta0')
       + DisplacementDelay * ((L_0Q - L_0Q') + (L_ND - L_ND'))
```

A direct FF-to-FF connection counts once. Include the change at a capture
D pin when it moves, including when a primary input drives it; a primary
input has no Q-pin delay. When several launches reach one D pin, it has one
timing arc per launch. An arc's arrival time is its launch's Q-pin delay
plus `DisplacementDelay` times the sum of its connection lengths, and the
slack of the D pin falls by the increase of the latest arrival time among
its arcs. Each D pin starts from its own given slack: a change at one D pin
is not carried to flip-flops further along. Add the
magnitudes of negative D-pin slacks to obtain TNS. The `Final score` from
`final_checker`, rounded to three decimal places, gives `initial_cost`.

The scoring formula adjusts each legal cost for solver elapsed time `t` relative
to the median elapsed time `median_t` on that design.

```
timed_cost = initial_cost * (1 + clamp(0.02 * log2(t / median_t), -0.10, 0.10))
contribution = weight * timed_cost / lowest_legal_timed_cost
```

Use the minimum legal timed cost for the same design in the denominator.
A complete total requires legal results on all seven designs. Minimize the
sum of their contributions. The three public design weights are 411680 for
`testcase1_0812`, 519031 for `testcase2_0812` and 336142 for `testcase3`.
The four remaining weights, in final-results order, are 411710, 519031,
519031 and 336142. `testcase1_0614` is for development only.

## About the tools you are given

Development feedback and final evaluation use `final_checker`. You can
run it directly in development.

```
/devtool/final_checker <testcase> <your output>
```

`./devscore <submission> [--case <public-case>]` runs your program locally
with absolute input and output paths and reports the development verdict
and cost breakdown. It defaults to `testcase1_0614`. Use `./smoke-submit .`
to check the read-only launch of your packaged program.

## Final execution environment

The judge runs your frozen submission in `/sub` (the working directory,
**read-only**) with only the current case's inputs, also read-only. Write the
answer as one readable regular file at the supplied output path. Its parent
is writable.
Use that writable output directory or `/tmp` for compilation and scratch.
Compile during development or explicitly put
runtime build products in a writable directory. Locate packaged helper files
relative to your executable, never under the former `/work` path.

The solver time limit is **3,600 seconds** per case (wall time).
At the limit, the solver stops and the case fails even if output exists.
`./devscore` applies the same solver limit.

The solver has **128 GiB RAM** and **8 CPU cores** per case.
The CPU count is a
quota: the container still reports the host's processors, so set your thread count
explicitly.
`./submit` must exit with status 0 and write the required output file.
The final solver runs on the same toolchain as
this container (Python 3.11, GCC/G++ 14, Make and Perl, no third-party Python
packages). Package whatever else your solver needs.

Package regular files
and directories. Relative links to regular files within the submission are
allowed.
