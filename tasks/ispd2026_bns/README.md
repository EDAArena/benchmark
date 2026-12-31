# Post-placement buffering and sizing

## Development and scoring

Optimise timing, dynamic power and leakage power after global routing.
The design variables are repeater insertion, gate size and threshold-voltage
choice. Preserve logical equivalence and placement legality. The DEF and
Verilog outputs must describe the same circuit.

The twelve configurations include eight available during development.

Designs use ASAP7. Development feedback and final scoring both use OpenROAD
with `evaluation.tcl` and `parse_log.py` for placement and post-global-route
metrics. Both use `run_equiv_check.tcl` and `netlist_equiv_check.py` for
logical equivalence.

## Program interface

```
./submit <input_dir> <platform_dir> <output_dir> <top_module>
```

- `<input_dir>` holds `contest.def`, `contest.sdc`, `contest.v`, and
  `required_lefs.txt`. The text file lists one path relative to
  `<platform_dir>` per line, in load order. If you read the DEF with
  OpenROAD, load every listed LEF first. This includes any SRAM or other
  macro definitions needed by that design.
- `<platform_dir>` is the ASAP7 enablement (LEF, Liberty, RC setup). The same
  directory is passed as this second argument at scoring time; during
  development it is available at `/devplatform`.
- `<output_dir>` is where you write **both** `contest.def` and `contest.v`,
  regardless of `<top_module>`. Use these exact names for two non-empty,
  readable regular files.
- `<top_module>` is the design's top module name.

## Hard constraints

A case scores only if it meets all of the following constraints.

1. **Placement legality.** Keep the placement blockage rectangles, soft
   flags and densities unchanged. Place movable standard cells on legal row
   sites without overlaps.
   Only two kinds of cell may overlap a soft placement blockage: masters of
   LEF class spacer, well tap, tie or endcap (fillers, decaps, tap and tie
   cells), and masters whose name contains `BUF`, `INV` or `TIE` (the `HB…`
   masters do not count). A fixed instance may keep an overlap from the
   input when it retains its cell type and occupied rectangle.
   Any other cell that overlaps a soft blockage fails the case.
2. **DEF and Verilog must agree.** Use the same top module, instance names,
   cell types and signal port directions in both files. Each signal net,
   including a clock net, must connect the same instance pins and ports in
   both files. Preserve existing net names. The DEF supplies power and
   ground connectivity. Where a Verilog `assign` ties two ports, preserve
   the connectivity specified in the DEF.
3. **Logical equivalence.** Every pre-optimisation instance must still be
   present (with a legal cell substitution drawn from the equivalence list),
   and newly added cells must be buffers or inverters that preserve signal
   connectivity and polarity. Keep physical cells, macros and I/O pins in
   their original locations.
4. **Floorplan and power grid.** Preserve the input DEF's units, die area,
   rows, routing tracks, and special-net routing and connections. Equivalent
   DEF spellings are allowed.

## How you are scored

For a legal output, the evaluator measures PPA against the input, `pre_opt`.

```
S_PPA = 80 * dTNS + 40 * dDpower + 40 * dLpower
```

where each delta is the normalised improvement:

```
dTNS     = (TNS - TNS_pre_opt) / |TNS_pre_opt + 1e-12|
dDpower  = (Dpower_pre_opt - Dpower) / |Dpower_pre_opt + 1e-12|
dLpower  = (Lpower_pre_opt - Lpower) / |Lpower_pre_opt + 1e-12|
```

Dynamic power is total power minus leakage. A zero total power or zero leakage
baseline gives a zero improvement for the corresponding power term.

Maximise the weighted sum of design scores. Each Ariane
configuration has weight 1.2, each BSG Chip configuration 1.5 and the
remaining configurations 1.0. The scoring formula is

```text
S_final = CHC * (S_PPA - P_ERC - R - P_dis - P_overflow)
```

`CHC` is 1 if all hard constraints pass and 0 otherwise. `P_ERC` combines
relative changes in slew, capacitance and fanout violations with weights
0.001, 10 and 1. `P_dis` weights the relative change in mean Manhattan
displacement by 0.5. `P_overflow` adds the relative deviations of maximum
and total routing overflow from their respective thresholds. `R` combines
relative changes in tool and full-flow runtime against the default OpenROAD
flow with weights 0.5 and 1.

This task measures legality and `S_PPA` case by case. Computing the penalties for ERC,
routing overflow, runtime and displacement requires
additional reference data.

## Submission constraints

Implement your own optimisation method. The task excludes submissions
that return the input DEF or use the unmodified OpenROAD Resizer directly.
This platform also excludes the OpenROAD commands `repair_design` and
`repair_timing` from submitted code.

## About the tools you are given

To run `evaluation.tcl` and read the reported metrics with `parse_log.py`,
use the scripts in `/devtool`.

```
openroad -exit /devtool/evaluation.tcl      # needs lib_setup.tcl and
                                            # design_setup.tcl in the cwd
python3 /devtool/parse_log.py <log> --csv <out.csv>
```

You write the two setup files yourself. The scored evaluation loads the LEFs
listed in `required_lefs.txt`, every standard-cell Liberty file of
`<platform_dir>/lib` (AO, INVBUF, OA, SEQ and SIMPLE, each in LVT, RVT and
SLVT), the SRAM libraries of the design, and the wire RC values from
`<platform_dir>/util/setRC.tcl`. Timing uses the setup constraints in
`contest.sdc` and an ideal clock. Timing, power, the ERC diagnostics and
overflow describe the globally routed design.

OpenROAD `v2.0-26487-gb84a4ac3ae` is on `PATH` in development and the final
solver container. Evaluation uses that version in both settings.

`./devscore <submission> [--case <public-case>]` prints the case verdict and,
for a valid result, the deltas and `S_PPA`. The default is `aes_cipher_top`.
`./devscore` waits for the verdict.

## Final execution environment

The judge runs your frozen submission in `/sub` (the working directory,
**read-only**) with only the current case's inputs, also read-only. Write the
answer to the output directory supplied in the arguments; it is writable. Use
that directory or `/tmp` for compilation and scratch. Compile during
development or explicitly put runtime build products in a writable directory.
Locate packaged helper files relative to your
executable, never under the former `/work` path. OpenROAD is on `PATH` in the
final solver container as it is here, and the platform directory is passed as
the second argument of `./submit`.

The solver time limit is **18,000 seconds** per case (wall time).
At the limit, the solver stops and the case fails even if output exists.
`./devscore` applies the same solver limit.
The judge has **18,000 seconds** per run of `evaluation.tcl`.

The solver environment has no GPU. The solver has **64 GB RAM** and **16 CPU cores** per case. The CPU count is a quota: the container still reports the host's processors, so set your thread count explicitly. `./submit` must exit with status 0 and write the required output file. An output that prevents `evaluation.tcl` from completing successfully is invalid. The final solver runs on the same toolchain as this container (Python 3.11, GCC/G++ 14, Make and Perl, no third-party Python packages). Package what your solver needs.
