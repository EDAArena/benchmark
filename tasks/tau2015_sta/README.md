# Incremental static timing analysis and CPPR

## Development and scoring

Eight circuits are available for development. Six additional circuits are used for final evaluation.

Build a block-based and path-based incremental static timing analysis (STA)
engine with Common Path Pessimism Removal (CPPR) that loads Early/Late Liberty
cell libraries, a gate-level Verilog netlist, SPEF RC parasitics, and initial
timing assertions, then processes an online stream of netlist/parasitic ECO
modifications and timing queries. **Maximise the design score**, which combines
accuracy against the reference timer with elapsed time and peak memory.

## Program interface

```
./submit <input_dir> <output_file>
```

Write your query responses as a readable regular file at `<output_file>`
(`timing.output`). Time and slack
units follow the benchmark libraries and SPEF header (picoseconds, `ps`, and
femtofarads, `fF`).

Both arguments to `./submit` are absolute paths. In development and final
evaluation, the last component of `<input_dir>` is `<design>`. The files
`<design>.tau*`, `<design>.timing` and `<design>.ops` share this name.
Resolve paths in the wrapper manifest and `read_spef` operations relative
to `<input_dir>`.

## Input files inside `<input_dir>`

1. **Wrapper manifest (`<design>.tau*`)** — one line with four whitespace-separated
   relative filenames inside `<input_dir>`:
   ```
   <early_lib>.lib <late_lib>.lib <initial_parasitics>.spef <netlist>.v
   ```
2. **Early and Late Liberty libraries (`*_Early.lib`, `*_Late.lib`)** — cell pin
   directions and capacitances, NLDM 2D look-up tables (or `scalar` tables) for
   `cell_rise`, `cell_fall`, `rise_transition`, `fall_transition` with
   `timing_sense` (`positive_unate`, `negative_unate`, `non_unate`), and
   `setup_rising` / `hold_rising` (or falling) timing checks on sequential
   elements. Identify clock-to-output arcs by `rising_edge` or `falling_edge`.
   Follow each table template's two variables. Linear interpolation and
   extrapolation apply on
   NLDM tables. For `non_unate` combinational arcs, both rising and falling
   source transitions propagate to each defined output transition.
3. **Gate-level Verilog (`<design>.v`)** — single flat `module` with `input`,
   `output`, `wire`, and gate/flip-flop instantiations (`CELL inst (.pin(net), ...);`).
   Internal pins are referenced as `<inst>:<pin>` (e.g. `u1:a`, `f1:ck`);
   primary inputs and primary outputs are referenced by port name (e.g. `inp1`,
   `out`).
4. **SPEF parasitics (`<design>.spef` and incremental `change*.spef`)** —
   `*D_NET` RC trees (`*CONN`, `*CAP`, `*RES`) in kΩ and fF. Include all wire
   capacitances, receiver pin capacitances and output loads in the driver load.
   For a sink, sum each resistance on the root-to-sink path multiplied by all
   capacitance below that resistance to obtain its Elmore delay `D`. Use the
   RC impulse response's second moment for slew degradation. With `B` computed
   by the same path sum using `C_i * D_i` in place of each node capacitance
   `C_i`, the slew is `sqrt(slew_in² + 2*B - D²)`. Use direct connections
   with zero wire delay where the network has no parasitics.
5. **Timing assertions (`<design>.timing`)**:
   ```
   clock <clk_pin> <period> <duty_cycle_pct>
   at    <pi_pin>  <early_rise> <early_fall> <late_rise> <late_fall>
   slew  <pi_pin>  <early_rise> <early_fall> <late_rise> <late_fall>
   rat   <po_pin>  <early_rise> <early_fall> <late_rise> <late_fall>
   load  <po_pin>  <cap>
   ```
   (`duty_cycle_pct` on the `clock` line is not used;
   sequential setup checks use one clock period `period`, and hold checks use
   zero cycle offset.)
6. **Incremental operations and queries (`<design>.ops`)** — executed
   sequentially in order:
   - Design modifiers (produce **no** output lines):
     - `insert_gate <inst_name> <cell_type>`
     - `remove_gate <inst_name>`
     - `repower_gate <inst_name> <new_cell_type>`
     - `insert_net <net_name>`
     - `remove_net <net_name>`
     - `read_spef <relative_spef_file>`
     - `disconnect_pin <pin_name>`
     - `connect_pin <pin_name> <net_name>`
     Apply each edit to the current circuit. A repower changes the cell
     type and retains its pin connections. `read_spef` replaces the listed
     nets' RC trees. Other nets retain their previous parasitics.
   - Block-based timing queries (each produces **one** numeric line):
     - `report_at -pin <pin> [-early|-late] [-rise|-fall]`
     - `report_rat -pin <pin> [-early|-late] [-rise|-fall]`
     - `report_slack -pin <pin> [-early|-late] [-rise|-fall]`
     When `-early`/`-late` is omitted, default to `-early`. When `-rise`/`-fall`
     is omitted, default to `-rise`. All slacks and upstream RATs are
     **post-CPPR**.
   - Path-based timing queries:
     - `report_worst_paths [-numPaths <K>] [-pin <pin>]` (defaults to `K = 1`
       when `-numPaths` is omitted; reports up to `K` worst post-CPPR paths
       globally or through `<pin>`).

For each mode and transition, propagate the minimum arrival time for early
analysis and the maximum for late analysis. Early slack is arrival minus
required time. Late slack is required time minus arrival. Use late launch
and early capture for setup, early launch and late capture for hold. For
sequential paths the shared launch/capture clock prefix can introduce
artificial pessimism. Credit its late-minus-early delay spread back to the
path slack and propagate the adjustment to upstream required times. The
reference can stop applying credit once a negative slack becomes positive.

## Output format (`timing.output`)

Every query in `<design>.ops` must produce a corresponding entry in
`timing.output` in exact order, with no extra records:

1. **For each `report_at`, `report_rat`, or `report_slack`**: one line holding
   a single floating-point number (e.g. `15.850` or `-132.644`). For undefined
   timing points (disconnected or unconstrained pins), output `987654.000` for
   undefined early `report_at`, late `report_rat`, and early/late
   `report_slack`, and `-987654.000` for undefined late `report_at` and early
   `report_rat`.
2. **For each `report_worst_paths`** (with requested limit `K`):
   ```
   report_worst_paths <M>
   Path 1: <RAT|Setup|Hold> <post_cppr_slack> <L> <E|L>
   <endpoint_pin> <R|F>
   ...
   <clock_or_pi_root_pin> <R|F>
   ...
   Path <M>: ...
   ```
   where `0 <= M <= K` (`M = 0` prints only `report_worst_paths 0` and zero
   `Path` blocks), `<RAT|Setup|Hold>` is `RAT` for a primary-output endpoint,
   `Hold` for an early sequential endpoint (`E`), and `Setup` for a late
   sequential endpoint (`L`), `<L>` is the exact number of `<pin> <R|F>` lines
   in that path, and pins are listed in reverse topological order from the
   constrained endpoint back to the primary input or clock source root
   (including the clock launch segment on sequential paths).

## How you are scored

1. **Structural validity first.** Missing output gives `NO_OUTPUT`. Any missing
   or extra query response, non-finite or non-numeric value, malformed `Path` block, or
   reported path count `M > K` fails the case as `INVALID`.
2. **Block-based Value Accuracy (`value_accuracy_pct`)** across all
   `report_at`, `report_rat` and `report_slack` queries:
   - For `report_slack`, if **both** the golden slack and your reported slack
     are non-negative (`>= 0`), the query receives full credit (`1.0`),
     accounting for CPPR positive-slack early cut-off.
   - Otherwise, let $\Delta = |v_{\text{out}} - v_{\text{golden}}|$ in `ps`:
     - $\Delta \le 0.1 \implies 1.0$ (`100%`)
     - $0.1 < \Delta \le 0.5 \implies 0.8$ (`80%`)
     - $0.5 < \Delta \le 1.0 \implies 0.5$ (`50%`)
     - $\Delta > 1.0 \implies 0.0$ (`0%`)
3. **Path-based Accuracy (`path_accuracy_pct`)** across all golden paths in
   `report_worst_paths` queries:
   - Each golden path matched identically by `(type, mode, pin-transition
     sequence)` earns `0.75` for path correctness plus `0.25 * slack_score`,
     where `slack_score` uses the same slack rule above (including full credit
     when both slacks are `>= 0`). A golden path absent from your reported
      paths for that query earns `0.0`. Matching is local to each query.
      A repeated path counts once with its last slack and consumes one entry
      for each report.
4. **Final Design Accuracy (`accuracy_pct`)**:
   $$\text{accuracy\_pct} = \frac{\text{value\_accuracy\_pct} + \text{path\_accuracy\_pct}}{2}$$
5. **Ranking.** For design `D`, use `A(D) = accuracy_pct / 100`.
   The composite score is defined as
   `A(D) * (70 + 20 * RF(D) + 10 * MF(D))`. The runtime factor `RF` and
   peak-memory factor `MF` reward lower use relative to the other entries
   for the same design. Maximise the arithmetic mean of the design scores.
   Development feedback reports the accuracy components.

## About the tools you are given

During development, `/devtool/goldenFileChecker.pl` and `/devtool/golden/*.output`
hold the supplied accuracy checker and golden outputs for the eight public
development designs.

`./devscore <submission> [case_id ...]` runs your submission on the selected
development benchmarks (or all eight when omitted) and prints the verdict JSON
with `accuracy_pct`, `value_accuracy_pct`, and `path_accuracy_pct`. `./devscore` waits for the verdict.

## Final execution environment

The judge runs your frozen submission in `/sub` (the working directory,
**read-only**) with only the current case's input directory, also read-only
(containing no `.output` file). Write the answer to the output file path
supplied in the arguments; its parent directory is writable. Use that directory
or `/tmp` for compilation and scratch. Compile during development or explicitly
put runtime build products in a writable directory. Locate packaged helper
files relative to your executable, never under the former `/work` path.

The solver time limit is **43,200 seconds** per case (wall time).
At the limit, the solver stops and the case fails even if output exists.
`./devscore` applies the same solver limit.

The solver has **128 GiB RAM** and **16 CPU cores** per case.
The CPU count is
a quota: the container still reports the
host's processors, so set your thread count explicitly. `./submit` must exit
with status 0 and write the output file. A non-zero exit or a missing output
file fails the case, even if the output file was written. An evaluation failure caused
by your output fails that
case as `INVALID`. An evaluation failure unrelated to your output leaves the
case unscored.

The final solver runs on the same toolchain as this container (Python 3.11, GCC/G++ 14, Make and Perl, no third-party Python packages). Package what your solver needs.
