# Functional ECO with behavioral change guidance

## Development and scoring

Use the eight public cases (`test01` through `test08`) for development.
Each case provides three flat combinational gate-level Verilog netlists:
`r1.v` (elaborated original specification), `r2.v` (elaborated new
specification), and `g1.v` (synthesized and optimized implementation of
`r1.v`, functionally equivalent to `r1.v`).

Final evaluation uses all 14 cases, the eight public cases and six
held-out cases. Your solver must generate a declarative
Verilog patch netlist `patch.v` (`module top_eco`) for `g1.v` such that the
patched `g1.v` is combinationally equivalent to `r2.v` while **minimising
`patch_cost`**. Smaller is better.

## Program interface

```
./submit <r1.v> <r2.v> <g1.v> <patch.v>
```

Write the ECO patch netlist to `<patch.v>`.

## Input netlists (`r1.v`, `r2.v`, `g1.v`)

Each input file defines a single flat combinational module named `top`
composed of scalar or `[msb:lsb]` vector `input`, `output`, and `wire`
declarations, primitive gates (`and`, `or`, `nand`, `nor`, `not`, `buf`,
`xor`, `xnor`; `test01` uses uppercase `AND`/`OR`), continuous `assign`
statements, and constants (`1'b0`, `1'b1`). No wire name in `r1.v`, `r2.v`,
or `g1.v` ends with `_in`.

## Output format and patch semantics (`patch.v`)

`<patch.v>` must define a single flat combinational module named **`top_eco`**:

```verilog
module top_eco (o1, a, o1_in, a_in);
  output o1, a;
  input o1_in, a_in;
  wire a, a_in, o1, o1_in;
  or eco_g2 (o1, o1_in, a_in);
  buf eco_g1 (a, 1'b1);
endmodule
```

- **Allowed primitives and statements.** Only primitive gates `{and, nand, or,
  nor, xor, xnor, not, buf}`, continuous wire/constant `assign` statements,
  and constants `{1'b0, 1'b1}` are allowed in `top_eco`. `not` and `buf` take
  one input. The other six primitives take two or more inputs. Give each
  named instance a unique name distinct from every signal name. Every output
  and every wire used as an input must have exactly one driver, and
  applying `top_eco` to `g1.v` must not introduce any combinational logic loop.
- **Output ports (all-fanout replacement).** Each output bit `w` of `top_eco`
  must name an existing signal bit in `g1.v` (primary input, internal wire, or
  primary output). Applying the patch disconnects `w` from its original driver
  in `g1.v` and connects all fanouts of `w` in `g1.v` (including primary
  outputs) to `top_eco`'s output `w`.
- **Input ports (pre-ECO vs post-ECO support).**
  - An input port with suffix `_in` (for example `x_in`, or `\y[7]_in ` for a
    single bus bit) connects to the **pre-ECO** original driver of `x` (or
    `y[7]`) in `g1.v`. If a signal in `g1.v` is both patched as an output of
    `top_eco` and read as pre-ECO support, its input port in `top_eco` **must**
    carry the `_in` suffix.
  - An input port without `_in` (for example `x`, or `\y[7] `) connects to the
    **post-ECO** signal in `g1.v`.
- **Patching single bits of a bus.** To patch or
  reference a single bit of a vector bus (such as `y[7]` in `g1.v`), use a
  Verilog escaped identifier starting with `\` and ending with whitespace
  (for example `\y[7] ` for the port/post-ECO bit, and `\y[7]_in ` for the
  pre-ECO bit). Declaring a multi-bit vector port in `top_eco` (such as
  `output [7:0] y;`) patches all declared bits of that bus and counts all of
  its bits as wires.

## How you are scored

1. **Functional equivalence.** `top_eco` is applied to `g1.v` and checked for
   combinational equivalence against `r2.v` using formal equivalence checking.
   Any malformed patch, combinational loop, or functional mismatch makes the
   case `INVALID` (0 points).
2. **Patch cost (`patch_cost`).** For a valid patch:
   $$\text{patch\_cost} = \text{num\_wires} + \sum_{g \in \text{primitives}} (\text{num\_inputs}(g) - 2) + \text{num\_constants}$$
   - `num_wires` is the number of distinct signal bits in `top_eco` (including
     all input bits, output bits, declared wire/bus bits, and implicit scalar
     wires).
   - Each primitive gate contributes `num_inputs - 2` (`not` and `buf` cost
     `-1`; a 2-input gate costs `0`; a 4-input gate costs `+2`).
   - `num_constants` is the number of distinct constants used among `{1'b0,
     1'b1}` (`0`, `1`, or `2`, even if a constant is used multiple times).
3. **Score.** For a valid patch of cost `N` on a given case, the
   score is `M / N`, where `M` is the minimum valid patch cost among all
   teams on that case. Maximize the sum over all 14 cases. A tie in the
   total is broken by shorter total runtime.

## Development feedback

`./devscore <submission> [--case test01..test08]` runs your solver on one
public case, applies `patch.v` to `g1.v`, verifies formal equivalence against
`r2.v`, and reports `patch_cost` and its breakdown. It defaults to `test01`.
If the platform interrupts your solver, it evaluates the patch already written.

## Final execution environment

The judge runs your frozen submission in `/sub` (the working directory,
**read-only**) with only the current case's `r1.v`, `r2.v`, and `g1.v`
mounted read-only. Write `patch.v` as a readable regular file at the output
path supplied in the fourth argument. Its parent is writable. Use that
directory or `/tmp` for compilation and scratch. Locate packaged helper files
relative to your executable, never under `/work`.

The solver time limit is **3,600 seconds** per case (wall time).
At the limit, the platform stops the solver and evaluates the output
already written. `./devscore` applies the same solver limit.

The solver has **128 GiB RAM** and **1 CPU** per case.
Parallel computation
with multiple threads or processes is not allowed.
An early non-zero exit or missing output fails the case.
The final solver runs on the
same toolchain as this container (Python 3.11,
GCC/G++ 14, Make and Perl, no third-party Python packages).
