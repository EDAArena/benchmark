# Hardware safety model checking with certificates

## Development and scoring

Develop on eight public sequential hardware verification benchmarks
(`anderson_3_p1`, `vis_vsa16a_p6`, `ponylink_txlen`, `picorv32_mutcx_p2`,
`h_arbiter`, `sw_ball2004_2`, `stack_p2` and `fib_37` — four unsafe/`sat` and
four safe/`unsat`). The inputs include AIGER 1.9 invariant constraints.
Final evaluation uses twelve other circuits.

Build a bit-level sequential hardware model checker. Determine whether
the single bad-state property `b0` is reachable. Output a machine-checkable
certificate, either a counterexample trace for `sat` or an inductive witness
circuit for `unsat`.

## Program interface

```
./submit <model.aig> <output_certificate>
```

Write your proof or counterexample certificate as a readable regular file at
`<output_certificate>` (`certificate.out`). An uncertified verdict is never
counted: only a valid certificate accepted by `aigsim` (for `sat`) or
`certifaiger` + LRAT proof checking (for `unsat`) scores `certified_solved = 1`.

**Where your files live at scoring time.** During development you run in
`/work` and everything you write is there. At scoring the container is rebuilt
and your submission is mounted at **`/sub`**; `./submit` is run with `/sub` as
the working directory. Both input and output paths are handed to you as
arguments and are absolute, so you never need to know either location — but a
helper you ship alongside must be found **relative to `./submit`**, not by an
absolute path into `/work`.

## Input format: binary AIGER 1.9 (`*.aig`)

Each input `<model.aig>` is a binary AIGER 1.9 sequential circuit with header:

```
aig M I L O A B [C [J [F]]]
```

where `M = I + L + A` is the maximum variable index, `I` is the number of
primary inputs (literals `2, 4, ..., 2*I`), `L` is the number of state latches
(literals `2*(I+1), ..., 2*(I+L)`, each specifying `<next_lit> [<reset_lit>]`
where omitted `<reset_lit>` defaults to `0`, `0`/`1` resets to constant
false/true, and `<reset_lit> == <latch_lit>` denotes an uninitialized latch),
`O = 0`, `A` is the number of delta-encoded two-input AND gates, **`B = 1`** is
the single bad-state literal `b0`, `C >= 0` is the number of invariant
constraint literals `c_0 .. c_{C-1}` that must evaluate to `1` at every cycle,
and `J = F = 0`.

Following the header, read L lines of latch definitions, one bad-state
literal and C invariant literals, then the binary AND gates. For gate
literal `lhs = 2*(I+L+1)` and each following even literal, decode two
unsigned little-endian base-128 differences. Each byte gives seven data
bits and a high continuation bit. Use `rhs0 = lhs - d0` and
`rhs1 = rhs0 - d1`. Literals 0 and 1 are constants. Toggle the low bit of
any literal to complement it. Symbols and comments follow the gates.

The model is **unsafe (`sat`)** iff there exists a finite execution $s_0, s_1,
\dots, s_k$ ($k \ge 0$) starting from a valid initial latch state $s_0$ such
that all `C` invariant constraints hold at cycles $0, \dots, k$ and bad literal
`b0` evaluates to `1` at cycle $k$. Otherwise the model is **safe (`unsat`)**.

## Output format (`certificate.out`)

Write **one** of the two supported certificate formats directly to
`<output_certificate>`:

### 1. Unsafe (`sat`) — AIGER witness trace (first line `1`)

```
1
b0
<initial_latch_bits: L characters in {0, 1}>
<cycle_0_inputs: I characters in {0, 1}>
...
<cycle_k_inputs: I characters in {0, 1}>
.
```

- Line 1 is `1` and line 2 is `b0`.
- Line 3 assigns all `L` latches at cycle `0` (`0` or `1` in latch order; any
  constant-reset latch must match its `0`/`1` reset value).
- Each subsequent `0`/`1` line of length `I` supplies primary inputs for cycle
  `0, 1, ..., k`, terminated by `.` on its own line.
- Simulating the trace with `aigsim -w -2 <model.aig> <certificate.out>` must
  keep all `C` invariant constraints `1` through cycle `k` and drive `b0 = 1`.
  The simulator also accepts `x` for unspecified bits under its two-valued
  mode. Submit exactly one trace ending with a single period on its own line.

### 2. Safe (`unsat`) — Certifaiger inductive witness circuit (`aig ` or `aag `)

Write a normal AIGER 1.9 circuit in **binary** (`aig ...`) or **ASCII**
(`aag ...`) format that simulates `<model.aig>` and is **1-inductive** under
Certifaiger's five combinational SAT obligations:

- **Simulation**:
  - *Reset*: $R_s\{K\} \wedge C_s \Rightarrow R'_s\{K\} \wedge C'_s$
  - *Transition*: $F_{st}\{K\} \wedge C_s \wedge C_t \wedge C'_s \Rightarrow F'_{st}\{K\} \wedge C'_t$
  - *Safety*: $C_s \wedge C'_s \wedge P'_s \Rightarrow P_s$ (where $P = \neg b_0$)
- **Inductiveness**:
  - *Base*: $R'_s\{L'\} \wedge C'_s \Rightarrow P'_s$
  - *Inductive*: $F'_{st}\{L'\} \wedge C'_s \wedge C'_t \wedge P'_s \Rightarrow P'_t$
- **Shared literal mapping**:
  - *Implicit default*: if the witness circuit contains no `= <lit>` symbol-table
    entries and no `c\nMAPPING ...` block, Certifaiger maps the first `I`
    witness inputs to the `I` model inputs and the first `L` witness latches to
    the `L` model latches.
  - *Explicit symbol-table mapping*. Map witness inputs/latches `i<idx>` or
    `l<idx>` via symbol names `= <model_literal>` (for example `l0 = 134`).
    Unmapped witness latches must have acyclic reset dependencies. Inputs
    and latches in ASCII `.aag` witnesses must use consecutive even literals
    `2, 4, ..., 2*(I'+L')`.

## How you are scored

Each benchmark is verified with the static certification suite:
`aigsim` for `sat` traces and `certifaiger` + `aigsplit` + `aigtocnf` +
`cadical --lrat` + `lrat-trim` for `unsat` witness circuits.

- Valid certificate -> `status = "VALID"`, `certified_solved = 1`.
- Missing output (`NO_OUTPUT`), malformed file, uncertified verdict, counterexample
  failing `aigsim`, or witness circuit failing any `certifaiger`/LRAT obligation ->
  fails the case.

Entries are ranked by the number of solved instances, counting
both `sat` and `unsat`. This task uses the certified count. Each accepted
certificate contributes one solved instance out of twelve.
The verifier has four CPU threads and 16 GB per certificate.

## About the tools you are given

During development, `/devtool/` provides the exact static verification tools
(`check`, `check_sat`, `check_unsat`, `certifaiger`, `aigsim`, `aigtoaig`,
`aigtocnf`, `aigsplit`, `cadical`, `lrat-trim`, `runlim`):

```
/devtool/check /devtask/anderson_3_p1.aig certificate.out
```

Note that `/devtool/` exists **only** during development and is **not** mounted
in the final solver container.

`./devscore <submission> [case_id ...]` runs your submission on the selected
public benchmarks (or all eight when omitted) and prints the verdict JSON.
`./devscore` waits for the verdict.

## Final execution environment

The judge runs your frozen submission in `/sub` (the working directory,
**read-only**) with only the current case's `.aig` file, also read-only. Write
the certificate to the output file path supplied in the arguments; its parent
directory is writable. Use that directory or `/tmp` for compilation and scratch.
Compile during development or explicitly put runtime build products in a
writable directory. Locate packaged helper files relative to your executable,
never under the former `/work` path.

The solver time limit is **3,600 seconds** per case (wall time).
At the limit, the solver stops and the case fails even if output exists.
`./devscore` applies the same solver limit.
The judge has **36,000 seconds** per certificate.

The solver has **120 GB RAM** and **32 CPU threads** per case. The CPU count is a quota: the container still reports the host's processors, so set your thread count explicitly. `./submit` must exit with status 0 and write the required output file. A certificate must pass verification for the case to count. The solver uses CPUs only. The final solver runs on the same toolchain as this container (Python 3.11, GCC/G++ 14, Make and Perl, no third-party Python packages). Package what your solver needs.

The feedback command is available for the eight public development benchmarks.
