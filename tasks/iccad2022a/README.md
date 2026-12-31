# Learning arithmetic operations from gate-level circuit

## Development and scoring

Use the 20 public cases (`test01` through `test20`, ranging from 35 to
11,227 primitive gates) for development.

Final evaluation here uses ten held-out circuits. Given a flattened
combinational Verilog netlist of primitive gates, extract its arithmetic
datapaths and produce synthesizable, functionally equivalent word-level
RTL. Reduce cost by at least 70% and minimize `rtl_cost`.

## Program interface

```
./submit -input <input_netlist.v> -output <output_rtl.v>
```

Write the extracted Verilog RTL to `<output_rtl.v>`.

## Input format

`<input_netlist.v>` is a single-module flattened combinational Verilog netlist
(`module top(...)`) composed of:
- scalar or `[msb:lsb]` vector `input`, `output`, and `wire` declarations,
- primitive gates (`and`, `or`, `nand`, `nor`, `not`, `buf`, `xor`, `xnor`),
- 2-value constants (`1'b0`, `1'b1`).

Do not assume fixed naming patterns for primary ports, internal wires, or gate
instances.

## Output RTL requirements

- Keep the top module named **`top`** and **do not change** the names, order,
  directions, unsigned declarations or `[msb:lsb]` ranges of primary ports
  (`output reg` is allowed when driving an output inside a combinational
  `always @(*)` block).
- Write one self-contained, purely combinational Verilog file synthesizable
  by Yosys. Use two-valued data. Pattern masks are allowed in `casex` and
  `casez` labels. Avoid directives, synthesis attributes, delays, state,
  recursive instantiation and references to other files.
- Only the operators and keywords below may be used:

| Construct / Operator | Cost contribution |
| --- | --- |
| `{a, b, ...}` concatenation | `1` per concatenated symbol |
| `{N{a, ...}}` replication (`N` positive constant) | `N` per replicated symbol |
| `x[i]`, `x[hi:lo]` bit-select / part-select | `1` per selection |
| `+`, `-`, `*`, `/`, `%`, `**` (constant exponent only) | `1` |
| `>`, `>=`, `<`, `<=`, `!`, `&&`, `||`, `==`, `!=`, `===`, `!==` | `1` |
| `~`, `&`, `\|`, `^`, `^~` / `~^` (**bit-wise**) | **`1` per bit** (context-determined width) |
| `&`, `~&`, `\|`, `~\|`, `^`, `~^` / `^~` (**unary reduction**) | `1` |
| `<<`, `>>`, `<<<`, `>>>` shifts | `1` |
| `cond ? a : b` conditional | `1` |
| `if` keyword | `1` (`else` costs `0`) |
| `case`, `casex`, `casez` items | `2` per non-`default` item (`default` costs `0`) |
| Primitive gate (`and`, `nand`, `or`, `nor`, `xor`, `xnor`, `not`, `buf`) | `1` per gate instance |
| Submodule instantiation | `module_cost` of the instantiated submodule |
| `module`, `endmodule`, `input`, `output`, `wire`, `reg`, `integer`, `parameter`, `signed`, `unsigned`, `$signed()`, `$unsigned()`, `assign`, `always`, `begin`, `end`, `endcase`, `for` (unrolled) | `0` |

For example, `assign x[9:3] = {a[7:4], b[3], c, 1'b0};` has cost `7` (`4`
concatenation symbols + `3` bit/part-selections).

Count each expression as written before ordinary arithmetic simplification,
including expressions in primitive arguments. Unroll `for` bodies at their
actual loop bounds. The loop control is free. Each submodule instance uses
its effective parameter values. A primitive contributes one unit in addition
to the cost of its arguments.

## How you are scored

1. **Synthesizability and formal equivalence.** Your output RTL is checked for
   2-value combinational equivalence against `<input_netlist.v>`. Any syntax
   error, disallowed construct, inferred latch, or functional mismatch makes
   the case `INVALID` (0 points).
2. **Mandatory 70% reduction gate.** Let `rtl_cost = module_cost(top)` of your
   output RTL and `baseline_cost = module_cost(input_netlist)` (the primitive
   gate count plus bit-select count of `<input_netlist.v>`). The reduction rate
   is:
   $$\text{reduction\_rate} = \left(1 - \frac{\text{rtl\_cost}}{\text{baseline\_cost}}\right) \times 100\%$$
   Every case **must** achieve `reduction_rate >= 70%` (`10 * rtl_cost <= 3 *
   baseline_cost`). A smaller reduction earns zero.
3. **Score.** Each passing circuit earns `100 * min_cost / rtl_cost`
   percent, where `min_cost` is the smallest qualifying cost for that
   circuit. The highest sum of case scores wins. Only the ten held-out circuits contribute to the sum.

## Development feedback

`./devscore <submission> [--case test01..test20]` runs your solver on one
public case, verifies synthesizability, formal equivalence, and the 70%
reduction threshold, and reports `rtl_cost`, `baseline_cost`,
`reduction_rate_pct`, and the operator cost breakdown. It defaults to `test01`.

## Final execution environment

The judge runs your frozen submission in `/sub` (the working directory,
**read-only**) with only the current case's `<input_netlist.v>` mounted
read-only. Write `<output_rtl.v>` as a readable regular file at the path
supplied after `-output`. Its parent is writable. Use that directory or `/tmp`
for compilation and scratch. Locate packaged helper files relative to your
executable, never under `/work`.

The solver time limit is **28,800 seconds** per case (wall time).
At the limit, the solver stops and the case fails even if output exists.
`./devscore` applies the same solver limit.

The solver has **128 GiB RAM** and **1 CPU** per case.
Parallel computation
with multiple threads or processes is not
allowed. `./submit` must exit with status 0 and write the required output file.
The final solver runs on the same toolchain as this container (Python 3.11,
GCC/G++ 14, Make and Perl, no third-party Python packages).
