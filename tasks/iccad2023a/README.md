# Multi-bit large-scale Boolean matching

## Development and scoring

Use the 10 public cases (`case01` through `case10`, with `max_pts`
ranging from 8 to 246 total output ports) for development.

Final evaluation here uses ten held-out cases. Each input consists of two
flattened combinational Verilog circuits (`circuit_1.v` and `circuit_2.v`)
and bus grouping hints (`input`). Find port mappings that maximize the
percentage of verified equivalent output ports (`match_score_pct`).

## Program interface

```
./submit <case_dir> <match_out>
```

`<case_dir>` is a directory containing `input`, `circuit_1.v`, and
`circuit_2.v`. Write your port matching result to `<match_out>`.

## Input files (`<case_dir>/input`, `circuit_1.v`, `circuit_2.v`)

1. **`input`** lists the file name of Circuit I (`circuit_1.v`), the number of
   buses $B_1$ in Circuit I followed by $B_1$ lines `<width> <port_1> ...
   <port_width>`, and then the file name of Circuit II (`circuit_2.v`), $B_2$,
   and $B_2$ bus lines:
   ```
   circuit_1.v
   4
   2 a0 a1
   2 b0 b1
   2 h0 h1
   2 m0 m1
   circuit_2.v
   4
   2 x0 x1
   2 y0 y1
   2 u0 u1
   2 w0 w1
   ```
   Ports within a bus are not
   guaranteed to be ordered LSB-to-MSB, some ports may not belong to any bus,
   and bus groupings are **advisory hints** rather than legality constraints
   (cross-bus and partial-bus matchings are permitted).
2. **`circuit_1.v` and `circuit_2.v`** each define a single flat combinational
   module `top` with scalar primary `input` and `output` ports, `wire`
   declarations, primitive gates (`and`, `or`, `nand`, `nor`, `not`, `buf`,
   `xor`, `xnor`), and constants (`1'b1`, `1'b0`).

## Output format (`<match_out>`)

Write one or more `INGROUP`, `OUTGROUP`, and `CONSTGROUP` blocks, each closed by
`END`:

```
INGROUP
1 + a0
2 + x0
END
INGROUP
1 + a1
2 - x1
2 + x2
END
OUTGROUP
1 + h0
2 - u0
END
CONSTGROUP
+ y3
- y4
END
```

- **`INGROUP ... END` and `OUTGROUP ... END`:** Each line inside is `<cir>
  <sign> <port_name>`, where `<cir>` is `1` (Circuit I) or `2` (Circuit II), and
  `<sign>` is `+` (positive phase) or `-` (inverted phase). Matching `1 + a` with
  `2 - x` sets `x = ~a`.
- **`CONSTGROUP ... END`:** Only primary **input** ports of **Circuit II** may
  be bound to constants:
  - `+ <input_name>` binds `<input_name>` in Circuit II to **`1'b0`**.
  - `- <input_name>` binds `<input_name>` in Circuit II to **`1'b1`**.
- **Hard constraints (a violation scores zero on that case)**
  1. Every primary input/output port of Circuit I and Circuit II may appear in
     **at most one** group across the entire file (unmatched ports are omitted
     and remain independent free inputs).
  2. Every `INGROUP` and every `OUTGROUP` must contain **exactly one** port from
     Circuit I and **at least one** port from Circuit II.

## How you are scored

1. **Constraint check.** Any syntax error, nonexistent port, or port appearing
   more than once makes the case `INVALID` (0 points). Each `INGROUP` and
   `OUTGROUP` must contain exactly one Circuit-I port and at least one
   Circuit-II port. A `CONSTGROUP` may only contain Circuit-II inputs.
   Violating either rule also makes the case `INVALID`.
2. **Per-group formal equivalence.** Under the input and constant bindings, an
   `OUTGROUP` with 1 Circuit-I output and $k$ Circuit-II outputs is verified
   equivalent if and only if **all $k$** Circuit-II outputs match the Circuit-I
   output (with specified `+`/`-` polarities) for all assignments to all free
   inputs. Each verified `OUTGROUP` awards $1 + k$ points; an unverified
   `OUTGROUP` awards $0$ points. At least one `OUTGROUP` must verify (`points >
   0`).
3. **Score.** Let `max_pts` be the sum of the output port counts of
   the two circuits. The case score is `100 * points / max_pts` percent.
   Maximize the sum of case percentages.

## Development feedback

`./devscore <submission> [--case case01..case10]` runs your solver on one
public case and formally verifies every `OUTGROUP` to report `match_score_pct`,
`matched_ports`, and `max_pts`. It defaults to `case01`. If the platform interrupts
your solver, it evaluates the output already written.

## Final execution environment

The judge runs your frozen submission in `/sub` (the working directory,
**read-only**) with only the current case directory mounted read-only. Write
`match.out` as a readable regular file at the output path supplied in the second
argument. Its parent is writable. Use that directory or `/tmp` for compilation
and scratch. Locate packaged helper files relative to your executable, never
under `/work`.

The solver time limit is **3,600 seconds** per case (wall time).
At the limit, the platform stops the solver and evaluates the output
already written. `./devscore` applies the same solver limit.

The solver has **128 GiB RAM** and **1 CPU** per case.
Parallel computation
with multiple threads or processes is not allowed.
The checker also evaluates the designated file after an early non-zero exit.
A missing file fails the case.
The final solver runs on the same toolchain as
this container (Python 3.11, GCC/G++ 14, Make and Perl, no third-party Python
packages).
