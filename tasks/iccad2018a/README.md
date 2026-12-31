# Smart EC: program-building for name mapping

## Development and scoring

Use the nine public cases (`case00` through `case08`) for
development. Each development case has both its mapping file (`caseXX.json`)
and sample shuffled name arrays (`caseXX.names.json`).

Final evaluation uses **15 held-out cases**.
For each case, your program receives a JSON object mapping golden design names
to revised design names and must synthesize a **self-contained Python 3
script** (`map.py`) that reconstructs the exact mapping when given the two
name lists in arbitrary shuffled order. **Minimise the byte size of `map.py`.**
Smaller is better.

## Program interface

```
./submit <map_in.json> <map.py>
```

Write the generated Python 3 script to `<map.py>`.

## Input

`<map_in.json>` is a JSON object mapping each golden design name (printable
ASCII string) to its corresponding revised design name:

```json
{
  "a[dog]": "a0",
  "b[dog]": "b0",
  "a[0][0]": "a_0_",
  "a[0][1]": "a_1_"
}
```

Note that multiple golden keys may map to the same revised name in some cases.

## Output: generated Python 3 script (`map.py`)

Your solver outputs a single self-contained Python 3 script `<map.py>` that
accepts two command-line arguments:

```
python3 map.py <name_in.json> <map_out.json>
```

- `<name_in.json>` is a JSON array of two string arrays `[keys_shuffled,
  values_shuffled]` of equal length, containing the exact multiset of keys and
  values from `<map_in.json>` in shuffled order.
- `<map_out.json>` must be written as a JSON object whose key-value pairs match
  `<map_in.json>` **100% exactly**.
- The two arrays are shuffled independently. Write one entry per key.
  Duplicate JSON keys fail the case.
- The generated script must be self-contained and use only the Python 3
  standard library. It runs in a fresh directory. Apart from its input, the
  script may read only files it creates in that directory. The decoder
  cannot execute external commands or use the network.

## How you are scored

1. **Exact correctness.** `map.py` runs in a fresh working directory under
   Python 3.11 (`-I -S`), with the arguments above. Any syntax error, runtime
   exception, forbidden external command, or single mismatched key-value pair
   makes the case `INVALID`.
2. **Script size.** The case objective is the **exact
   size of `map.py` in bytes** (`script_bytes`, counting all characters/bytes
   including whitespace and newlines). **Smaller is better.**
3. **Ranking.** Rank correct entries by increasing `script_bytes`.
   At equal size, the shorter elapsed time of `./submit` ranks higher.
   This time excludes the decoder run. Places 1 through 6 earn 10, 7, 5,
   4, 3 and 2 points respectively. Other valid entries earn 1 point.
   Invalid entries earn 0. Maximize the sum over the 15 cases.

## Development feedback

`./devscore <submission> [--case case00..case08]` runs your solver on one
public case and executes the generated `map.py` in isolation to verify exact
mapping reconstruction and report `script_bytes`. It defaults to `case01`.

## Final execution environment

The judge runs your frozen submission in `/sub` (the working directory,
**read-only**) with only the current case's `<map_in.json>`, also read-only.
Write `map.py` as a readable regular file at the output path supplied in the
arguments. Its parent is writable. Use that directory or `/tmp` for compilation
and scratch. Locate packaged helper files relative to your executable, never
under `/work`.

The solver time limit is **1,800 seconds** per case (wall time).
At the limit, the solver stops and the case fails even if output exists.
`./devscore` applies the same solver limit.
The generated `map.py` has a separate limit of **900 seconds** per run.

The solver has **128 GiB RAM** and **1 CPU** per case.
Parallel computation
with multiple threads or processes is not allowed
in `./submit`. `./submit` must exit with status 0 and write the required output file.
The final comparison starts after the decoder returns its JSON file.

The final solver runs on the same toolchain as
this container (Python 3.11, GCC/G++ 14, Make and Perl, no third-party Python
packages).
