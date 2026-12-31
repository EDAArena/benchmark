# High-performance clock network synthesis

## Development and scoring

Build a clock distribution network from one source to every sink. Minimise
**total clock capacitance** subject to the slew and local clock skew limits
under process and supply variations.

The development circuit `sample` uses 10 Monte Carlo SPICE simulations.
Each of the eight scored circuits uses 500 simulations.

## Program interface

```
./submit <input_dir> <output_dir>
```

Write your clock network as a readable regular file at
`<output_dir>/clock.res`. Coordinates and distances are in nanometres (`nm`),
capacitances in femtofarads (`fF`), resistances in Ohms, and delays and slews
in picoseconds (`ps`).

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
files it refers to (`clkinv0.subckt` and `clkinv1.subckt`).

```
0 0 5000000 5000000              <- lower-left x,y  upper-right x,y (nm)
source 0 0 0 0                   <- source id, x, y, buffer id
num sink 7
1 1200000 1300000 35             <- sink id, x, y, load cap (fF)
2 4000000 1200000 35
...
num wirelib 2
0 0.0001 0.0002                  <- wire type id, R (Ohm/nm), C (fF/nm)
1 0.0003 0.00016
num buflib 2
0 clkinv0.subckt 1 35 80 61.2    <- buf id, subckt, inverted?, in-cap, out-cap, out-R
1 clkinv1.subckt 1 4.2 6.1 440
nominal vdd 1.0                  <- nominal supply voltage (V)
variation vdd 0.15               <- uniform supply voltage variation range (+/-7.5%)
variation wire 0.1               <- uniform wire width variation range (+/-5%)
limit slew 100                   <- 10%-90% slew limit (ps)
limit localskew 5.999            <- local clock skew limit (ps)
localskew distance 600000        <- Manhattan distance threshold for local skew (nm)
num simulation 10                <- number of Monte Carlo SPICE runs
num blockage 4                   <- then one "llx lly urx ury" line per blockage
1000 1000 1000000 2800000
...
```

The first line is `<llx> <lly> <urx> <ury>`. Sink load capacitance can vary by
sink. Write internal node coordinates as finite numbers; decimal points and
scientific notation are allowed. The buffer output resistance in `buflib` is a
linearised estimate; SPICE simulates the actual transistor subcircuit in
`clkinv0.subckt` and `clkinv1.subckt` with the 45 nm PTM model card
`tuned_45nm_HP.pm` at $75\,^\circ\text{C}$.

**Monte Carlo variation model.** In each of the `num simulation` SPICE runs
(with deterministic Perl random seed `srand(1)` under `-f`), the clock source
transition edge (rising or falling, 100 ps 10%–90% input ramp) is chosen at
random, each inverter instance receives an independent supply voltage drawn
uniformly from `vdd * (1 + variation_vdd * (U - 0.5))`, and each wire segment
receives an independent width factor `w = 1 + variation_wire * (U - 0.5)`
scaling its segment resistance by `w` and its segment capacitance by `1 / w`
($U \sim \text{Uniform}[0, 1)$). Nominal total clock capacitance is unaffected
by the variation draws.

**Blockages constrain buffers only.** A clock wire may route over a blockage;
an inverter may not be placed inside one or on its boundary
(`llx <= x <= urx` and `lly <= y <= ury`). Source and sink pins may sit inside
blockages. Blockage rectangles may touch or overlap.

## Output

```
sourcenode 0 0                   <- node id of the source, then the source id
num node 21
1 1250000 0                      <- node id, x, y
...
num sinknode 7
25 1                             <- node id, then the sink id it serves
...
num wire 20
0 1 0                            <- from node, to node, wire type id
...
num buffer 9
1 2 0                            <- from node, to node, buffer id
...
```

Follow these rules when writing the network.

- `sourcenode` names the source node first and the input's source id second.
- Every sink in the input appears exactly once as a `sinknode` (never naming
  the source id).
- End the file after the declared buffer rows. The evaluator gives nodes
  short internal identifiers so the SPICE waveform table covers every
  monitored inverter input and sink, including those with long names.
- Node ids in `sourcenode`, `node` and `sinknode` must be distinct when
  compared without regard to case. Use ASCII letters, digits and `_`. The
  exact names `__none__`, `no_orig` and `__internal__` are reserved, along
  with names that begin with any case spelling of `SEG_NODE_`.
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

1. **Legality first.** A result is illegal (`INVALID`) if any of these fails:
   - **Slew.** At every sink and at every inverter input, the 10%–90%
     transition time must be at most `limit slew` in every simulation. Every
     monitored node must cross the 10%, 50% and 90% supply thresholds.
   - **Local clock skew (95th percentile).** In each simulation $m$, the worst
     local clock skew $\text{wLCS}_m$ is the maximum arrival-time difference
     $|t_{50}(s_i) - t_{50}(s_j)|$ over all pairs of sinks whose Manhattan
     distance $|x_i - x_j| + |y_i - y_j|$ is at most `localskew distance`
     (where $t_{50}$ is the 50% $V_{\text{dd}}$ crossing time). Let
     $s_0 \le s_1 \le \dots \le s_{N-1}$ be the $N$ (`num simulation`) sorted
     $\text{wLCS}$ values and $k = \lfloor (N - 1) \cdot 95 / 100 \rfloor$.
     The 95th-percentile local clock skew
     $\text{wLCS}_{95} = (s_k + s_{k+1}) / 2$ must be at most
     `limit localskew`.
   - **Blockages.** No inverter may sit inside a blockage or on its boundary.
   - **Structure and polarity.** Every sink is reached once, every node is
     connected to the source, and the clock arrives at every sink non-inverted.
2. **Then total clock capacitance (`cap_fF`)**: the sum of nominal wire
   capacitance across all wire segments, all sink load capacitances, and the
   input and output parasitic capacitances of all inverters (including the
   automatic source inverter).
3. **Ranking.** Rank legal results by increasing `cap_fF`. Break
   ties by lower 95th-percentile worst local clock skew (`wlcs_p95_ps`),
   then shorter solver CPU time. Minimise the sum of the eight circuit ranks.

A wire's length is the Manhattan distance between its endpoints. A wire of
zero length connects its endpoints with no resistance or capacitance. A wire
longer than 500 µm (`500000` nm) is segmented into roughly equal pieces of at
most 500 µm, each modelled as a $\pi$-segment.

## About the tools you are given

Development feedback and final scoring use the Perl evaluator (`-f -v 1`), `ngspice`
and the model card `tuned_45nm_HP.pm`. To run a simulation
directly during development, put the design, the two `.subckt` files, the
model card and your result in the same scratch directory and pass bare file
names:

```
mkdir run && cp <input_dir>/* run/ && cp /devtool/tuned_45nm_HP.pm run/ && cp clock.res run/
cd run && perl /devtool/eval*.pl -f -v 1 <name> clock.res tuned_45nm_HP.pm
```

A simulation prints per-run skew lines and a final summary line such as:

```
    nominal skew 2.315 (ps) wLCS 1.842 (ps)
sample clock.res wLCS 2.910 (ps) C 3985.400 (s 245.000 b 1160.300 w 2580.100)(fF) maxNominalSkew 3.104
```

Note that the summary line's `wLCS` field is the maximum over all runs, whereas
legality and tie-breaking use the 95th percentile computed over all `N`
per-simulation `wLCS` lines.

`./devscore <submission> [sample]` gives a legality verdict and, for a legal
result, total clock capacitance (`cap_fF`) and 95th-percentile local clock
skew (`wlcs_p95_ps`) on the starter design. `./devscore` waits for the verdict.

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

The solver has **128 GiB RAM** and **2 CPU cores** per case.
The CPU count is a
quota: the container still reports the
host's processors, so set your thread count explicitly. `./submit` must exit
with status 0 and write the output file. A non-zero exit or a missing output
file fails the case, even if the output file was written. An evaluation failure caused
by your output fails that
case as `INVALID`. An evaluation failure unrelated to your output leaves the
case unscored.

The final solver runs on the same toolchain as this container (Python 3.11, GCC/G++ 14, Make and Perl, no third-party Python packages). Package what your solver needs. It does have `ngspice` at the same version as here, and the two `.subckt` files come with the case input; the model card `tuned_45nm_HP.pm` and the evaluator script do not, so bundle copies next to `./submit` if your solver uses them.
