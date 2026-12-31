# Incremental Placement Optimization

## Development and scoring

Optimise timing, power and wirelength subject to logical equivalence and
placement legality. The design variables are gate sizing, repeater insertion
and cell locations. Six designs are available for development. Final
evaluation covers these six designs and seven held-out designs.

## Program interface

```bash
./submit <input_dir> 1.0 1.0 1.0 <output_path>
```

- `<input_dir>` is one design directory; its files are listed under Input.
- The three positional weights for TNS, power, and wirelength are fixed at
  `1.0 1.0 1.0`. Your program receives all three arguments.
- Write the complete resulting DEF as a regular file at `<output_path>`, whose
  filename is **`sol.def`**. The judge reads no other output file.
- Each final solver run has up to eight CPU cores. It has no GPU.

## Input

| File | Contents |
| --- | --- |
| `<name>.v` | Gate-level netlist |
| `<name>.def` | Legal initial placement (seed) with the netlist |
| `<name>.sdc` | Timing constraints |
| `<name>.lef` / `<name>.scl` | Cell geometry and row definitions |
| `ASAP7/` | Shared Liberty and LEF files at the read-only path `/devplatform`, in development and at scoring |

`<name>` is the directory name of `<input_dir>`, and `<name>.def` is the
design. The directory also holds partial copies of it (`<name>.cells.def`,
`<name>.fp.def`), Bookshelf files (`.aux`, `.nodes`, `.nets`, `.pl`, `.wts`)
and auxiliary files (`<name>.spef`, `<name>_cell_info.csv`,
`<name>.macros.json`, an `INSTA_*` folder and, in some designs, more,
including a `<name>.def.bak`). The judge scores the DEF you write against
`<name>.def` and `<name>.sdc` only: `<name>.def` is the reference for placement
and connectivity, and `<name>.sdc` gives the timing constraints.

The ASAP7 7 nm library provides four threshold-voltage flavours of standard
cell (LVT, RVT, SLVT and SRAM). The platform also supplies SRAM macros, which
are separate from the SRAM-flavour standard cells.

## Output requirements

1. **Equivalence.** Preserve every original instance and its connected pins.
   Connect each pin to at most one signal net. A resized cell must have the
   same Liberty pin directions, function expressions and sequential equations
   as the original. Newly inserted cells must be library buffers or inverters.
   Through any inserted cells, each original load and output port must still
   have the same logical driver and polarity. A signal net with two drivers,
   a signal net with none,
   a chain of inserted cells that leads back to its own input, an inserted
   cell with a pin left unconnected, and a signal pad without an `INPUT` or
   `OUTPUT` direction in the DEF each fail equivalence.
2. **Placement legality.** Give every component a `PLACED` or `FIXED` location
   with an orientation. OpenROAD's `check_placement` must report no violation
   of sites, rows, regions, cell-edge spacing, padding, one-site gaps, fixed
   supply vias or overlaps in the DEF you submit, using the platform LEF. Its
   blocked-layer diagnostics do not reject. Keep every I/O port where it is:
   on its layer, on the same edge of the die, over the same stretch of that
   edge. The orientation and the placement point you write for a pad may
   differ from the input DEF's, and its rectangle may lie inside the die
   instead of outside it. Keep fixed cells unchanged, including their `FIXED`
   status, and keep the `UNITS`, `DIEAREA` and `ROW` statements of the input
   DEF as they are. Development feedback reports the category of a rejection.
3. **Library membership.** Use the supplied library for every added instance.

Submit a well-formed DEF. A DEF that fails equivalence or placement legality,
or that OpenROAD cannot read, is invalid for that design.

## Scoring

Rank entries by decreasing score on each design. Its final
results use signed improvements over a reference. Positive values improve
on the reference. With the three supplied weights equal to 1, the formula is

```text
PPA_score = improvement_TNS + improvement_power + improvement_HPWL
S = 1000 * PPA_score + 50 * D_score + 30 * RT_score
```

For a metric `x` with positive reference value, the improvement is
`(reference_x - x) / reference_x`.
Timing uses the magnitude of TNS. `D_score` is the improvement in average
Manhattan displacement per cell and `RT_score` is the improvement in runtime.
The scoring formula uses per-metric reference values derived from legal entries
on that design.

This evaluation measures HPWL, total power and the magnitude of TNS.
Development feedback uses the input placement as `seed`, with `seed_tns`
equal to its absolute TNS.

```text
d_hpwl  = (seed_hpwl  - hpwl)  / seed_hpwl
d_power = (seed_power - power) / seed_power
d_tns   = (seed_tns   - |tns|) / seed_tns
```

Higher values indicate greater improvement. Zero matches the input.

**Wirelength measurement.** HPWL is the sum over nets of the half-perimeter
of the net's bounding box, taken over the placement points of its cells and
one point for each I/O pin: the middle of the stretch where the pin's port
meets the edge of the die, not the placement point the DEF states for the pad
and not pin offsets. A pin with several ports is taken where the first of
them in `<name>.def` meets the edge, and a port away from the edge is taken
at the centre of its rectangle. Nets with fewer than two points count as
zero. The seed and your DEF are measured with the same I/O points.

**Timing and power measurement.** The judge runs OpenROAD on your DEF,
through `eval_def.tcl`: it loads every `*nldm*.lib` in `/devplatform/LIB`,
the technology LEF and the LEFs in `/devplatform/LEF`, reads your DEF and
`<name>.sdc` without its `set_clock_latency` commands, sources
`/devplatform/setRC.tcl` (signal wires take the M3 RC
values, clock wires the M5 values), runs `estimate_parasitics -placement`,
and reports setup TNS from `report_tns` and total power (internal, switching
and leakage, in watts) from `report_power`. This is a single-corner,
placement-based estimate with no routed parasitics: the SRAM macro libraries
are not loaded, and transition or other timing violations are not checked.
The seed's TNS and power are measured the same way from `<name>.def`.
OpenROAD is available for your own runs (see Final execution environment):
it is the build the judge runs. `/devtool/eval_def <name>.def [<name>.sdc]`
runs that measurement on a DEF of yours in this container. It is
`eval_def.tcl` with the design made an argument, and prints the TNS, WNS and
power tables. The tool reads the SDC as written, `set_clock_latency`
commands included; give it a copy of the SDC without those lines to measure
as the judge does.

## Development feedback

```bash
./devscore <submission> [public-design]
```

Development feedback and final scoring use the same placement evaluator.
The command runs one public design (`des` unless a design is named) and
returns the verdict. A valid result includes the three native metrics and
improvements relative to the seed placement. An equivalence rejection names
the instance, pin, pad or DEF statement responsible; a placement rejection
reports the OpenROAD category. If the platform interrupts your solver, it evaluates
the output already written. `./devscore` waits for the verdict.

## Optimization considerations

Sizing, buffering and relocation interact: the parasitic estimate is derived
from the placement, so moving cells changes delay and power as well as
wirelength, and every resized or inserted cell must still fit on legal sites.

## Final execution environment

The judge runs your frozen submission in `/sub` (the working directory,
**read-only**) with only the current case's inputs, also read-only. Write the
answer to the output path supplied in the arguments; its parent is writable.
Use that writable output directory or `/tmp` for compilation and scratch.
Compile during development or explicitly put runtime build products in a
writable directory. Locate packaged helper files relative to your
executable, never under the former `/work` path.

The solver time limit is **7,200 seconds** per case (wall time).
At the limit, the platform stops the solver and evaluates the output
already written. `./devscore` applies the same solver limit.

The solver has **32 GiB RAM** and **8 CPU cores** per case. The CPU count is a quota: the container still reports the host's processors, so set your thread count explicitly. An early non-zero exit or a missing output file fails the case. The final solver has the same toolchain as this container (Python 3.11, GCC/G++ 14, Make and Perl, no third-party Python packages). Package what your solver needs. OpenROAD is on `PATH` in both this container and the final solver.
