# FPGA dual-output LUT mapping

You are given a flattened FPGA netlist. Every cell except the combinational
gates is a Pango `GTP_*` primitive already: registers, memories, I/O, and also
combinational ones such as `GTP_INV`, `GTP_LUT6CARRY` or ROMs. Map every
combinational gate to LUTs so that the netlist uses as few LUT resources as
possible, with as few levels of LUTs as possible.

## What you are given

For one case, the input directory contains `design_<N>.v`, a Verilog netlist with

- **one module**, already flattened;
- `GTP_*` primitives, to be left exactly as they are; in some designs they
  include `GTP_LUT1` … `GTP_LUT6` cells, which count as LUTs with their pins,
  and `GTP_LUT6CARRY` cells, which count neither as LUTs nor as pins;
- combinational gates of five yosys internal types only:
  `$_AND_`, `$_OR_`, `$_XOR_` (two inputs `A`, `B`), `$_NOT_` (`A`), and
  `$_MUX_` (`A`, `B`, select `S`), all one bit wide, output `Y`;
- wires and the constants `1'b0` / `1'b1`.

Example instance lines:

```
$_OR_  u1 (.A(nt_rst), .B(N145 ), .Y(N145_1 ));
$_MUX_ u4 (.A(nt_prescale[9]), .B(prescale[12]), .S(N10), .Y(_N145));
```

In the files the gate types are written escaped (`\$_AND_`) and each
connection is on its own line. A design may declare vector ports and wires,
connected by bit-select.

## Program interface

```
./submit <design.v> <output.v>
```

Write the mapped netlist to `<output.v>`. The path you are given ends in
`design_syn.v`; that file is the scored output.

## Output netlist

- Structured Verilog with the same module name and ports.
- **No combinational gate remains**: every `$_*_` cell is replaced by
  `GTP_LUT1` … `GTP_LUT6` or by `GTP_LUT6D`.
- Preserve each original `GTP_*` instance's name, type, parameters and
  connected signals. Keep its pin connections named and preserve their widths.
- Additional instances must be LUTs. The names of newly added LUT instances
  follow Verilog identifier rules.
- Connect every LUT pin by name, as in the examples below; a pin given only by
  its position is invalid, and so is a pin the LUT does not have.
- Connect all six inputs and both outputs of a `GTP_LUT6D`. Unused inputs may
  be tied to constants. On a single-output LUT you may omit an unused input. Empty
  named-pin connections such as `.I5()` are invalid.
- Preserve the function of every port and every pin of an original `GTP_*`
  instance. When reusing an internal wire, keep its function. Give a wire
  whose function you change a new name, or drop the old name.

### `GTP_LUTk`

```
GTP_LUT3 #(.INIT(8'hca)) cell_2913_lut (.I0(net_639), .I1(net_629), .I2(net_2806), .Z(net_619));
```

`INIT` has `2^k` bits. Read the input pattern from `I(k-1)` down to `I0`
as a binary index into the truth table, with `I0` as the least significant bit.

### `GTP_LUT6D` — one LUT, two outputs

```
GTP_LUT6D #(.INIT(64'h....)) name (.I0(a), .I1(b), .I2(c), .I3(d), .I4(e), .I5(f), .Z(z6), .Z5(z5));
```

- Use the named `INIT` parameter for the 64-bit table. `Z` uses all 64
  truth-table bits indexed by `I5..I0`. `Z5` uses
  `INIT[31:0]` indexed by `I4..I0`, so `Z5` equals `Z` with `I5 = 0`.
- It counts as **one** LUT and as **six** input pins.
- `Z` and `Z5` must depend on at least one common input.

Simulation models of the LUT primitives are in `/devtool/pango_sim.v`; the
library definitions of all primitives are in `/devtool/pango_lib.v`.

## Cost

Lower is better. The formula uses real division and truncates the result to
an integer (40.5 becomes 40).

```
cost = (max_level / 20 + 1) * num_of_luts * 10 + num_of_pins
```

- `max_level`: the longest chain of LUTs. Primary inputs and outputs of
  non-LUT primitives start at level 0. A `GTP_LUT2` … `GTP_LUT6` adds one
  level to the maximum level of its connected inputs, including ties to
  constants. A LUT with all inputs omitted has level 0.
  - A `GTP_LUT1` that passes or inverts a signal adds one level:
    **`D_out = D_in + 1`**. A constant table or a fixed or omitted input
    gives a LUT1 with no signal dependency and level 0.
  - A `GTP_LUT6D` adds one level separately for `Z` and `Z5`. Each uses
    the deepest input position that affects its truth table after applying
    constants. Tied pins can affect depth even when their effects cancel
    in the netlist.
- `num_of_luts`: number of `GTP_LUT1..6` plus `GTP_LUT6D`.
- `num_of_pins`: LUT inputs. `GTP_LUTk` contributes `k`, `GTP_LUT6D`
  contributes 6 — whether or not an input is connected or tied to a constant.

## Invalid submissions

1. an unmapped combinational gate remains;
2. the output is not logically equivalent to the input, or its equivalence is
   not proven;
3. the output contains an unsupported cell type;
4. a `GTP_LUT` with more than 6 inputs appears;
5. the output contains a combinational loop, or either output of a
   `GTP_LUT6D` connects to one of that instance’s inputs;
6. `GTP_LUT6D` outputs `Z` and `Z5` share no input;
7. an original `GTP_*` instance is renamed, removed or rewired, or one of its
   parameters is changed;
8. a LUT has a pin it does not have, or one given only by its position;
9. the output is empty or unreadable by Yosys.

## How you will be scored

The eight development designs have reference costs in
`design_<N>_base.txt`. The evaluator computes a ratio for each of the 17
held-out designs. Let `base` be the cost of the reference mapping on that
design. A successful mapping must pass the Yosys mapping and equivalence
checks. Repeated runs on the same input must produce the same output.

For a successful mapping, the ratio is `max(0.7, 1 + (base - cost) / base)`.
A failed mapping has ratio `0.6`. Maximise the design-set score, 100 times
the geometric mean of the 17 ratios. The ranking breaks ties in overall
score by fewer failed designs, then by higher design-set score.

Use `./devscore` for the scored cost. The standalone `score` command
in `/devtool/yosys` omits LUT1 levels. EDA Arena uses its resource
counts and measures depth including LUT1 stages for both the submission
and the reference.

## Development feedback

```
./devscore <submission> [design]
```

runs your program from a writable temporary directory on four public designs
and reports the cost, baseline ratio and equivalence verdict. Pass a design
name to select any of the eight public designs in `/devtask`.
`./devscore` and final scoring use the contest Yosys flow. For a faster
self-check, the development copy of `/devjudge/judge.py` accepts `--final`.
This option tries a local LUT equivalence proof before running the contest
flow on unresolved cases. It only checks the design and mapping you supply.

## Final execution environment

The judge runs your frozen submission in `/sub` (the working directory,
**read-only**) with only the current case's inputs, also read-only. Write the
answer as a regular file at the supplied output path. Its parent is writable.
Use that writable output directory or `/tmp` for compilation and scratch.
Compile during development or explicitly put
runtime build products in a writable directory. Locate packaged helper files
relative to your executable, never under the former `/work` path.

The solver time limit is **1,800 seconds** per case (wall time).
At the limit, the solver stops and the case fails even if output exists.
`./devscore` applies the same solver limit.

The solver has **15 GB RAM** and **8 CPU cores** per case. The CPU count is a quota: the container still
reports the host's processors, so set your thread count explicitly.
`./submit` must exit with status 0 and write the required output file.
An evaluation failure caused by your output
fails that case as `INVALID`. An evaluation failure unrelated to your output
leaves the case unscored.

The final solver runs on the same toolchain as this container (Python 3.11, GCC/G++ 14, Make and Perl, no third-party Python packages). Package what your solver needs. Package the Yosys binary if your solver uses it.
