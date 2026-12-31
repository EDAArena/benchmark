# Logic regression on high dimensional Boolean space

## Development and scoring

Use the ten open cases (`case01` through `case10`) and the small
`sample` case for development. Each case provides an input-output variable
specification (`io_info.txt`) and an executable black-box input-output relation
generator (`iogen`).

Final scoring uses 20 cases, ten public and ten held out. On each case,
your program queries `iogen` with input pattern batches and must
emit a minimal combinational gate-level Verilog circuit (`circuit.v`) whose
input-output relation matches `iogen` with **at least 99.99% accuracy** across
100,000 hidden test patterns. **Minimise the number of 2-input primitive
gates.** Smaller is better.

## Program interface

```
./submit <io_info.txt> <iogen> <circuit.v>
```

- `<io_info.txt>`: path to the variable specification file.
- `<iogen>`: path to the executable black-box input-output relation generator
  for this case.
- `<circuit.v>`: output path where your program writes the synthesized Verilog
  circuit.

## Black-box oracle (`iogen`) and input format

### `<io_info.txt>`

Line 1 gives `<n_inputs> <n_outputs>`. Line 2 lists the `<n_inputs>` input
variable names followed by the `<n_outputs>` output variable names, separated
by whitespace:

```
6 2
A0 A1 A2 B0 B1 B2 O0 O1
```

### Calling `<iogen>`

Your solver invokes `<iogen>` as a subprocess:

```
<iogen> <in_pat.txt> <io_rel.txt>
```

- `<in_pat.txt>` must use LF (`\n`) line endings with no trailing whitespace on
  any line:
  - Line 1: `<n_inputs> <n_patterns>`
  - Line 2: the `<n_inputs>` input variable names in the exact order of
    `<io_info.txt>`
  - Next `<n_patterns>` lines: space-separated `0`/`1` values for each input
    variable.
- `<io_rel.txt>` is written by `iogen`:
  - Line 1: `<n_inputs> <n_outputs> <n_patterns>`
  - Line 2: input variable names followed by output variable names
  - Next `<n_patterns>` lines: space-separated `0`/`1` input values followed by
    the corresponding `0`/`1` golden output values.

Wait for each `iogen` call to finish. The task permits one active
computation at a time, including the oracle. The executable is a query
client. The generator runs under a separate user and shares the solver's
CPU and wall-time budget. The task forbids decompiling
`iogen` and using static or offline data to generate the result.

## Output Verilog format (`circuit.v`)

1. Only **one module** named `top` may appear (`module top (...); ... endmodule`).
2. Declare all primary inputs (`input ...;`), primary outputs (`output ...;`),
   and any internal nets (`wire ...;`) matching `<io_info.txt>` without
   redeclaring any identifier.
3. Use **only lowercase built-in primitive gates**:
   - 2-input gates (counted in circuit size): `and`, `nand`, `or`, `nor`,
     `xor`, `xnor` — strictly 2 inputs `(out, in1, in2)`.
   - 1-input gates (**not** counted in circuit size): `buf`, `not` — strictly
     1 input `(out, in1)`.
   - Do **not** use `inv` or uppercase gate names (`AND`, `BUF`, etc.).
4. Constant assignments may use `assign var = 1'b0;` / `assign var = 1'b1;` or
   `buf (var, 1'b0);` / `buf (var, 1'b1);`.
5. Use **positional port association only** (`and g1 (out, i1, i2);` or
   `and (out, i1, i2);`). Named port association (`.A(...)`) is forbidden.
6. Place each primitive gate instantiation on its own line. The circuit must be
   a combinational DAG with no combinational loops and a single driver per
   used internal wire and primary output. Use distinct instance names and
   fill all positional ports. Use ordinary unescaped scalar identifiers.

```verilog
module top (A0, A1, A2, B0, B1, B2, O0, O1);
input A0, A1, A2, B0, B1, B2;
output O0, O1;
wire w1, w2, w3, w4, w5;
xnor (w1, A0, B0);
xnor (w2, A1, B1);
xnor (w3, A2, B2);
and (w4, w1, w2);
and (O0, w4, w3);
and (w5, A2, B2);
buf (O1, w5);
endmodule
```

## How you are scored

Each scored case uses a fixed private set of 100,000 distinct test vectors.
The six-input development sample uses all 64 vectors and requires all 64
to match.

1. **Structural validity and accuracy gate (>= 99.99%).** Your `circuit.v` is
   parsed under the format rules above and simulated against `iogen` on
   100,000 hidden test patterns. A pattern counts as a match only when **all**
   primary outputs of `circuit.v` match the golden `iogen` outputs on that
   pattern. If `accuracy < 99.99%` (`< 99,990 / 100,000` exact full-vector
   matches), the case is `INVALID` (0 points).
2. **Circuit size (`two_input_gates`, minimise).** For every valid circuit
   meeting `accuracy >= 99.99%`, the objective is the number of 2-input
   primitive gates (`and`, `nand`, `or`, `nor`, `xor`, `xnor`). `buf`, `not`,
   and `assign` statements are not counted. **Smaller is better.**
3. **Ranking.** On a passing case, the score is
   `10 * min_gates / team_gates`, where `min_gates` is the smallest
   qualifying gate count on that case. Maximize the sum over all 20 cases
   (up to 200 points). Break ties by higher average accuracy across all
   cases, then by lower total elapsed time across all cases.

## Development feedback

`./devscore <submission> [--case sample|case01..case10]` runs your solver on
one open case (defaulting to `case02`) and evaluates `circuit.v` for structural
legality, pattern accuracy, and 2-input primitive gate count. If the platform
interrupts your solver, it evaluates the circuit already written.

## Final execution environment

The judge runs your frozen submission in `/sub` (the working directory,
**read-only**) with only the current case's `io_info.txt` and `iogen`, also
read-only. Write `circuit.v` as a readable regular file at the output path
supplied in the arguments. Its parent is writable. Use that directory or `/tmp`
for temporary `iogen` pattern files, compilation, and scratch. Locate packaged
helper files relative to your executable, never under `/work`.

The solver time limit is **3,600 seconds** per case (wall time).
At the limit, the platform stops the solver and evaluates the output
already written. `./devscore` applies the same solver limit.

The solver has **128 GiB RAM** and **1 CPU** per case.
Parallel computation
with multiple threads or processes is not allowed.
If `./submit` exits early, it must return status 0. A missing output file fails the case.
The final solver runs on the same toolchain as this container (Python 3.11, GCC/G++
14, Make and Perl, no third-party Python packages).
