# Hardware Trojan detection on gate-level netlists

## Development and scoring

The 30 public designs include their labels in `dev/pub_designXX.golden.txt`.

Final scoring evaluates **60 held-out designs** (40 Trojaned and 20
Trojan-free). Each invocation receives one netlist named `design.v`.
For each netlist, determine whether it contains a hardware
Trojan and, if so, identify every gate instance belonging to the Trojan.
Maximize the total points.

## Program interface

```
./submit -netlist <input.v> -output <output.txt>
```

Write your detection result as a readable regular file to `<output.txt>`.

## Input

Each input is a flattened single-module gate-level Verilog netlist (`module top`)
composed solely of:

- 2-input primitive gates: `and`, `or`, `nand`, `nor`, `xor`, `xnor`
- 1-input primitive gates: `not`, `buf`
- Flip-flops: `dff` instances with ports `.RN`, `.SN`, `.CK`, `.D`, `.Q`
- Wires and Boolean constants (`1'b0`, `1'b1`)

## Output

Write one of two exact text formats:

- If the netlist is **Trojan-free**:
  ```
  NO_TROJAN
  ```
- If the netlist is **Trojaned**:
  ```
  TROJANED
  TROJAN_GATES
  g01
  g02
  ...
  END_TROJAN_GATES
  ```

List one gate instance name per line inside `TROJAN_GATES ... END_TROJAN_GATES`.
Every listed instance name must appear in the input netlist and may appear at
most once. An empty list predicts no locations and earns zero F1. Blank lines
are ignored. No extra records may appear outside these keywords.

## How you are scored

1. **Classification correctness**: Misclassifying a Trojaned netlist as
   `NO_TROJAN` or a Trojan-free netlist as `TROJANED` yields **`0.0` points**
   for that case.
2. **Trojan-free case correctly classified**: **`2.0` points**.
3. **Trojaned case correctly classified**: **`2.0 + F1` points** (up to `3.0`),
   where:

   $$\text{Precision} = \frac{\text{TP}}{\text{TP}+\text{FP}}, \quad \text{Recall} = \frac{\text{TP}}{\text{TP}+\text{FN}}, \quad \text{F1} = \frac{2\,\text{TP}}{2\,\text{TP}+\text{FP}+\text{FN}}$$

   evaluated over the exact set of golden Trojan gate instance names.
4. **Total**: Sum of points across all 60 held-out cases (maximum
   possible total: $40 \times 3 + 20 \times 2 = 160.0$ points). **Higher is
   better.** An invalid or missing result earns zero points.

## Development feedback

`./devscore <submission> [--case pub_design00..pub_design29]` runs your solver
on one public design and prints the JSON verdict (`status`, `objective`,
classification accuracy, `tp`/`fp`/`fn`, `precision`, `recall`, `f1`). It
defaults to `pub_design00`.

## Final execution environment

The judge runs your frozen submission in `/sub` (the working directory,
**read-only**) with only the current case's netlist, also read-only. Write the
answer as a readable regular file at the output path supplied after `-output`.
Its parent is writable. Use that directory or `/tmp` for compilation and
scratch. Locate packaged helper files or model parameters relative to your
executable, never under `/work`.

The solver time limit is **1,800 seconds** per case (wall time).
At the limit, the solver stops and the case fails even if output exists.
`./devscore` applies the same solver limit.

The solver has **16 GB RAM** and **4 CPU cores** per
case. The CPU count is a quota: the container still reports the host's
processors, so set your thread count explicitly. `./submit` must exit with status 0
and write the required output file. The solver uses CPUs only. The solver environment
provides Python 3.11 (standard library), GCC/G++ 14, Make and Perl.
Package all other required dependencies with the submission.
