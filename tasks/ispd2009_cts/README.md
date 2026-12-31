# Clock network synthesis

## Development and scoring

The four development circuits are `s1r1`, `s2r1`, `s3r1` and `s4r3`.
Final scoring uses seven other circuits.

Build a clock distribution network that connects one clock source to every
clock sink, and **minimise the clock latency range (CLR)** — the spread of
arrival times across all sinks, simulated by SPICE at every supply voltage the
design lists.

## Program interface

```
./submit <input_dir> <output_dir>
```

Write your clock network as a readable regular file at
`<output_dir>/clock.res`.
Coordinates and delays are in nanometres and picoseconds.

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

## Input: one text file plus the buffer models

The input directory holds the design file `<name>` and the two `.subckt`
files it refers to (`clkinv0.subckt` and `clkinv1.subckt`). The following
excerpt is from `s1r1`.

```
0 0 9000000 9000000              <- lower-left x,y  upper-right x,y
source 0 0 0 0                   <- source id, x, y, buffer id
num sink 81
1 381463 653736 35               <- sink id, x, y, load cap (fF)
2 352226 1484651 35
...
num wirelib 2
0 0.0001 0.0002                  <- wire type id, R (Ohm/nm), C (fF/nm)
1 0.0003 0.00016
num buflib 2
0 clkinv0.subckt 1 35 80 61.2    <- buf id, subckt, inverted?, in-cap, out-cap, out-R
1 clkinv1.subckt 1 4.2 6.1 440
simulation vdd 1 1.2             <- SPICE supply voltages to simulate
limit slew 100                   <- slew limit (ps)
limit cap 60000                  <- total capacitance limit (fF)
num blockage 0                   <- then one "llx lly urx ury" line per blockage
```

The first line is `<llx> <lly> <urx> <ury>`. Sink load capacitance can vary by
sink. Write internal node coordinates as finite numbers. Decimal points and
scientific notation are allowed. The buffer output resistance is an estimate.
Each voltage in `simulation vdd` applies to all inverters in that simulation.
Wire resistance and capacitance are fixed across the voltage settings.

**Blockages constrain buffers only.** A clock wire may route over a blockage;
a buffer may not be placed inside one or on its boundary. Pins may sit inside
blockages. Blockage rectangles may touch or overlap.

## Output

```
sourcenode 0 0                   <- node id of the source, then the source id
num node 81
1 381463 653736                  <- node id, x, y
...
num sinknode 81
82 1                             <- node id, then the sink id it serves
...
num wire 81
0 1 0                            <- from node, to node, wire type id
...
num buffer 81
1 82 1                           <- from node, to node, buffer id
...
```

Follow these rules when writing the network.

- `sourcenode` names the source node first and the input's source id second.
- Every sink in the input appears exactly once as a `sinknode`.
- Node ids in `sourcenode`, `node` and `sinknode` must be distinct when
  compared without regard to case. Use ASCII letters, digits and `_`. The
  exact names `__none__` and `no_orig` are reserved, along with names that
  begin with any case spelling of `SEG_NODE_`.
- Every wire and buffer endpoint must name a declared node. Each connection
  joins two different nodes and uses a type id from the input's library.
  Every declared node must be connected to the source through wires and
  buffers.
- A buffer connects two nodes **at identical coordinates** (a `sinknode` sits
  at its sink's coordinates, the source node at the source's).
- **Polarity.** The clock must arrive at every sink non-inverted. One inverter
  of the type named in the `source` line is inserted automatically at the
  source, so every path from the source to a sink must pass through an odd
  number of your own inverters (both library cells invert). Two nodes joined by
  a wire have the same polarity and two nodes joined by an inverter have
  opposite polarities; each node must get the same polarity along every path
  that reaches it.

## How you are scored

1. **Legality first.** A result is illegal if any of these fails:
   - **Slew.** At every sink and at every inverter input, the 10 %–90 %
     transition time must be at most `limit slew` for every voltage and edge.
     These nodes must reach the 10 %, 50 % and 90 % thresholds.
   - **Capacitance.** The total clock capacitance — of all wires, all sink
     loads, and the input and output of every inverter, including the
     automatic one at the source — must be at most `limit cap`.
   - **Blockages.** No inverter may sit inside a blockage or on its boundary.
   - **Structure and polarity.** Every sink is reached, every node is
     connected to the source, and the clock arrives at every sink non-inverted.
2. **Then CLR**, from SPICE simulation at each listed supply voltage:
   `CLR = max arrival − min arrival` over all sinks, all voltages and both
   clock edges. An arrival time is when a node crosses half the supply voltage,
   measured from the clock input.
3. **Ranking.** Rank legal results on each circuit by increasing
   CLR. Break ties by lower total capacitance, then shorter solver CPU time.
   The smallest sum of ranks over the seven circuits wins.

Wires may join points diagonally. Wire length is the Manhattan distance
between the endpoints. A zero-length wire connects them with no resistance
or capacitance. A wire longer than 500 µm is split into roughly equal
segments, each modelled as one resistance with half its capacitance at
either end. The clock input is a ramp with a 100 ps (10 %–90 %) slew.

## About the tools you are given

Development feedback and final scoring use the Perl evaluator with `ngspice`
and the model card `tuned_45nm_HP.pm`. To run a simulation directly, put the
design, the two `.subckt` files, the model card and your result in the same
scratch directory. Pass the design and result as bare file names.

```
mkdir run && cp <input_dir>/* run/ && cp /devtool/tuned_45nm_HP.pm run/ && cp clock.res run/
cd run && perl /devtool/eval*.pl <name> clock.res tuned_45nm_HP.pm
```

The simulation reports CLR in ps and total capacitance in fF.

`./devscore <submission> [s1r1 s2r1 s3r1 s4r3]` reports legality and,
for a legal result, CLR and total capacitance on the selected development
circuits. The default is all four. `./devscore` waits for the verdict.

## Final execution environment

The judge runs your frozen submission in `/sub` (the working directory,
**read-only**) with only the current case's inputs, also read-only. Write the
answer to the output directory supplied in the arguments; it is writable. Use
that directory or `/tmp` for compilation and scratch. Compile during
development or explicitly put runtime build products in a writable directory.
Locate packaged helper files relative to your
executable, never under the former `/work` path.

The solver time limit is **86,400 seconds** per case (wall time).
At the limit, the solver stops and the case fails even if output exists.
`./devscore` applies the same solver limit.

The solver has **128 GiB RAM** and **4 CPU cores** per case.
The CPU quota can
differ from the processor
count reported by the host.
`./submit` must exit with status 0 and write `clock.res`.

An evaluation failure caused by your output fails that case as `INVALID`. An
evaluation failure unrelated to your output leaves the case unscored.

The final solver runs on the same toolchain as this container (Python 3.11, GCC/G++ 14, Make and Perl, no third-party Python packages). Package what your solver needs. It does have ngspice at the same version as here, and the two `.subckt` files come with the case input; the model card `tuned_45nm_HP.pm` and the evaluator script do not, so bundle copies next to `./submit` if your solver uses them.
