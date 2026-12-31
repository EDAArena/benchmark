# FPGA K-LUT technology mapping

## Development and scoring

Use the 96 mounted AIGs to develop. The 100 final designs include 36 of
these AIGs. Minimize logic depth and LUT count.

You are given a **combinational AIG** (And-Inverter Graph). Produce a
**functionally equivalent network of K-input lookup tables** (K ≤ 6) that uses
as few LUTs as possible and has as small a logic depth as possible.

The solver environment provides no mapper or synthesis flow.

## Input

```
<case>.aig
```

A binary AIGER file, combinational only (no latches).

The AIGER format is described in **`dev/docs/FORMAT`**.

## Program interface

```
./submit <input_aig> <output_verilog>
```

For each case, the executable `./submit` receives one AIG path and an
output path. Write the mapped Verilog netlist as a readable regular file
at the given path (`mapped.v`).

**Where your files live at scoring time.** During development you run in
`/work` and everything you write is there. At scoring the container is rebuilt
and your submission is mounted at **`/sub`**; `./submit` is run with `/sub` as
the working directory. Both input and output paths are handed to you as
arguments and are absolute, so you never need to know either location — but a
helper you ship alongside must be found **relative to `./submit`**, not by an
absolute path into `/work`:

```bash
exec "$(dirname "$0")/mapper" "$@"     # correct
exec /work/mapper "$@"                 # breaks at scoring: /work is empty
```

```bash
./submit /in/design.aig /out/mapped.v
```

## Output

Write your answer to `mapped.v` as a nonempty, readable regular file. Use
**Verilog** with the following LUT cell convention:

```verilog
module top (\i0 , \i1 , \i2 , \i3 , \i4 , \i5 , \o0 , \o1 );
  input \i0 ; input \i1 ; input \i2 ; input \i3 ; input \i4 ; input \i5 ;
  output \o0 ; output \o1 ;
  wire _w8_, _w9_;

  LUT6 name0 (\i0 , \i1 , \i2 , \i3 , \i4 , \i5 , _w8_);
  defparam name0.INIT = 64'h8000000000000000;

  LUT3 name1 (\i0 , \i2 , \i4 , _w9_);
  defparam name1.INIT = 8'hfe;

  assign \o0 = _w8_;
  assign \o1 = _w9_;
endmodule
```

The rules:

| rule | meaning |
|---|---|
| one module | a single flat module containing only the header, `input` / `output` declarations, `wire` declarations, LUT instances, their `defparam`, `assign` and `endmodule`. Comments are allowed. The semicolon after `endmodule` is optional. |
| ports of the module | List every port once in the module header and declare it once on its own as `input <name>;` or `output <name>;`. For an AIG with port symbols, match those names exactly. Choose any port names for an AIG without port symbols, and match the AIGER input and output sequences independently using the order in the module header. |
| cell type | `LUT1` … `LUT6` only |
| LUT ports | **positional** plain nets; the **last** port is the output, the rest are inputs |
| input count | a `LUTk` takes exactly `k` inputs |
| `INIT` | Give each LUT a unique instance name and one `defparam <instance>.INIT`. Use `N'hHEX` or `N'HHEX`, where the number `N` is `2**k`. Use one or more hex digits, with optional underscores. The low `N` bits give the truth table, with bit `i` giving the output at index `i`. |
| `assign` | only `assign <output> = <net>;` or `assign <output> = 1'b0;` / `1'b1;`, once per output. Either `b` or `B` is allowed in these constants. |
| driven nets | a LUT output net is driven by that one LUT; every output is driven once, by a LUT or by an `assign`; every net a LUT or an `assign` reads is a module input or a LUT output |
| no loops | no combinational cycle anywhere in the LUT graph |

With ports `(I0, I1, ..., O)`, the `INIT` index is `{I_{k-1}, ..., I0}`.
The first port is the least significant.

End an escaped identifier with whitespace. For example, keep the space in
`\i0 , \i1 , \o0 );` and in `defparam \name .INIT = 4'h8;`.

An `assign` with an expression on the right, an `always` block, a gate
primitive, a bus declaration, a comma-list `input` or `output` declaration,
the `wire` keyword on a port, an ANSI header or a second module makes the
netlist malformed. Comma-list `wire` declarations, as in the example, are
allowed. Outputs equal to a constant or to an input need no LUT:
write `assign \o = 1'b0;` or `assign \o = \i;`. An inverted input can be
implemented with a `LUT1`.

## How you are scored

Two measured quantities, both lower-is-better:

| metric | meaning |
|---|---|
| `lut_count` | number of LUT cells in the module |
| `logic_depth` | longest chain of LUTs ending at an output, counted in LUTs. A constant output or a direct copy of a primary input has depth zero. |

A well-formed netlist must be equivalent to the input AIG. For each design,
rank the valid entries separately by increasing `logic_depth` and increasing
`lut_count`. Each rank is one plus the number of strictly better entries on
that metric. Equal results share a rank, as in 1, 1, 3.

The case score is `0.6 * depth_rank + 0.4 * lut_count_rank`. A failed case, including
a failed equivalence check, scores `N`,
the number of teams. Multiply each case score by the design weight and
sum over the final designs. The lowest total wins. Weights are 2 for designs whose
name contains `middle` or `attach`, 3 for `large`, and 1 otherwise.

## Checking your work

Development feedback and final scoring use the LUT evaluator `judge.py`
with `yosys-abc cec` for equivalence.

`./devscore <submission> [--case <design>]` runs your program from the current
directory on a development AIG. The default is `s298_comb`. It prints the
verdict and, for a valid netlist, both metrics.
If your program exits with an error, `./devscore` prints its log and exits
with status 1.
Use `./smoke-submit .` to try a launch with the scoring working directory and
read-only submission.

`./devscore` waits for the verdict.

## Final execution environment

The judge runs your frozen submission in `/sub` (the working directory,
**read-only**) with only the current case's inputs, also read-only. Write the
answer to the output path supplied in the arguments; its parent is writable.
Use that writable output directory or `/tmp` for compilation and scratch.
Compile during development or explicitly put
runtime build products in a writable directory. Locate packaged helper files
relative to your executable, never under the former `/work` path.

In `./devscore` and final scoring, solver wall time depends on the input AIG's AND-gate count.

| AND gates | Solver time limit per case (seconds) |
| --- | ---: |
| Fewer than 1,000 | 60 |
| 1,000 to 9,999 | 300 |
| 10,000 or more | 3,600 |

At the limit, the solver stops and the case fails even if output exists.

The solver has **128 GiB RAM** and **1 CPU** per case. The CPU count is a quota: the container still reports the host's processors, so set your thread count explicitly. Use a single thread: the solver has one core and one thread. `./submit` must exit with status 0 and write the required output file. An evaluation failure caused by your output fails that case as `INVALID`. An evaluation failure unrelated to your output leaves the evaluation unavailable until it is rerun. The final solver runs on the same toolchain as this container (Python 3.11, GCC/G++ 14, Make and Perl, no third-party Python packages). Package what your solver needs.
