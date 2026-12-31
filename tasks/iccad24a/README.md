# Reinforcement logic optimization for a general cost function

## Development and scoring

Develop on the supplied netlist. Minimize raw estimator cost for each
netlist–estimator pair while preserving its function.

You are given a flattened gate netlist, a cell library that defines every
available standard cell, and a **black-box cost function estimator**. Write a
program that rewrites the netlist into a functionally equivalent one built only
from library cells, with the lowest cost the estimator will report.

## What you are given

The solver receives the following three paths:

| file | contents |
|---|---|
| `design<N>.v` | the netlist to optimize |
| `lib1.json` | the cell library |
| cost query command | a callable client for the case's estimator |

Development supplies `design1.v`, `lib1.json` and `cost_estimator_2` in
`/work/dev`. This evaluation uses eight held-out netlist–estimator pairs.
Use the library and cost command provided for the current case.

## Program interface

```
./submit -netlist <in.v> -library <lib.json> -cost_function <estimator> -output <out.v>
```

`<out.v>` is the path passed to `-output`: write the optimised netlist to
exactly that path as one readable regular file named `design_optimized.v`.

**Lower cost is better.** The case is scored on the cost the estimator reports
for your netlist, subject to it being functionally equivalent to the input.

- run single-threaded, with one computation at a time
- call the command passed to `-cost_function` as
  `<estimator> -library <lib.json> -netlist <x.v> -output <cost.txt>`.
  Use the supplied library unchanged. The query counts towards your solver's wall time
  and shares its CPU quota.
  A successful run writes one line, `cost = <number>`, to `cost.txt` and
  prints it. Use a fresh output path for each call. Read a cost only if
  the command exits successfully and the new file contains a finite
  `cost = <number>` record.

## Netlist format (input)

The input is already flattened: one top module, no hierarchy. It contains

- primitive gates `and, or, nand, nor, not, buf, xor, xnor`
- wires, and the constants `1'b0` / `1'b1`
- scalar primary inputs and outputs only

Three conventions matter and all are visible in the data:

1. **Instances in the input use primitive names and list the output first.**
   The two-input gates carry `(Y, A, B)` and `not`/`buf` carry `(Y, A)`:

   ```
   or g0 ( n77 , n86 , n73 );      // n77 = n86 | n73
   not g4 ( n16 , n10 );           // n16 = ~n10
   ```

2. **The module header is spread over several lines.** The port list and the
   `input`, `output` and `wire` lists may wrap; do not assume one declaration
   per line.

3. **The top module is named `circuit`.** Use that name in every cost query
   and in the output.

## Netlist format (output)

The output must be a flattened Verilog netlist with one module in which

- the top module keeps the input name **`circuit`**,
- the scalar primary ports keep their names, directions and count, in
  the original module port order and the original order within each direction's
  declarations,
- every instance uses a **library cell name**. For positional connections,
  use **the library's pin order `(A, B, Y)`**, or `(A, Y)` for `buf`/`not`.

  ```
  and_1 g0(a,b,y1);               // y1 = a & b
  not_9 g4(n10,n16);              // n16 = ~n10
  ```

Use LF line endings and a non-ANSI header (`module <name>(<ports>);`).
Write separate `input …;` and `output …;` declarations, optional `wire …;`
declarations and library-cell instances, followed by `endmodule`.
Comments, extra whitespace and line breaks inside an instance are allowed.
You can connect pins by name (`.A`, `.B`, `.Y`) and use `1'b0` and `1'b1` as
cell inputs. The example shows the complete format.

```
module circuit (a, b, c, d, e, f, g, h, o);
  input a, b, c, d, e, f, g, h;
  output o;
  and_1 g0(a,b,y1);
  and_1 g1(c,d,y2);
  and_1 g2(e,f,y3);
  and_1 g3(g,h,y4);
  and_1 g4(y1,y2,y5);
  and_1 g5(y3,y4,y6);
  and_1 g6(y5,y6,o);
endmodule
```

Four example netlists are in `/devtask/examples/`. Two show how to use a
constant cell input.

The cell library is JSON-like. `information.cell_num` and
`information.attribute_num` give the counts, and `information.attributes`
names the per-cell attributes. The `cells` array has at least one cell for
each primitive gate type. Each cell has `cell_name` and `cell_type`.
Attributes ending in `_f` represent floating-point values and those ending
in `_i` represent integers. Choosing among cells of the same type is part
of the problem.

## How you will be scored

1. **Equivalence is required.** Your netlist must compute the same function as
   the input on every input assignment. A netlist that is not equivalent, or
   that the estimator cannot read, scores nothing for the case.

2. **Cost.** The supplied estimator measures the cost of the final netlist.
3. **Ranking.** For each combination of netlist, constraints and
   estimator, a legal result earns `100 * min_cost / cost` percent, where
   `min_cost` is the lowest legal cost for that combination. Maximize the
   sum of the case scores.

## Development feedback

```
./devscore <submission>
```

runs your program on the development case from its submission directory.
Development feedback and final scoring use `equiv.py` (Yosys and ABC CEC)
for equivalence and the case's supplied `cost_estimator_<k>` for cost.
If the platform interrupts your solver, it evaluates the output already written. It
returns without a verdict (exit status 2) when feedback is
unavailable. `./devscore` waits for the verdict.

## Final execution environment

The judge runs your frozen submission in `/sub` (the working directory,
**read-only**) with only the current case's inputs, also read-only. Write the
answer to the output path supplied in the arguments; its parent is writable.
Use that writable output directory or `/tmp` for compilation and scratch.
Compile during development or explicitly put runtime build products in a
writable directory. Locate packaged helper files relative to your
executable, never under the former `/work` path.

The solver time limit is **10,800 seconds** per case (wall time).
At the limit, the platform stops the solver and evaluates the output
already written. `./devscore` applies the same solver limit.

The solver has **128 GiB RAM** and **1 CPU** per case. The CPU count is a quota: the container still reports the host's processors, so set your thread count explicitly. An early non-zero exit or a missing output file fails the case. Cost queries use the same local interface as in development. The final solver runs on the same toolchain as this container (Python 3.11, GCC/G++ 14, Make and Perl, no third-party Python packages). Package what your solver needs.
