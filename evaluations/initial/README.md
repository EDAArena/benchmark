# EDA Arena 1.0 results

[Leaderboard](../../LEADERBOARD.md) · [Per-task tables](../../tasks/README.md) · [Model IDs and harness versions](models.json) · [CSV](summary.csv) · [Delivery index](deliveries.json)

Each model had a 12-hour development budget per task. The development workspace and solver ran offline. The model could use the task's public designs and development feedback. Held-out designs first reached the submitted program at evaluation time. One selected run represents each model and task.

## Read the results

The task tables rank the models and the public reference by the contest metric. The overall leaderboard averages the relative scores with equal weight per domain. Each relative score compares engineering measurements against a fixed reference. A model's contest rank can change when the field changes. [Scoring](../../SCORING.md) · [Measurements by task](results/) · [Overall scores](leaderboard.json)

The CSV gives one row per selected run. `rank` is the overall model rank. `relative_rank` and `contest_rank` include the public reference for that task. A blank contest rank indicates that the solver did not qualify under the contest rules.

Input tokens include cached reads and writes. Request counts cover successful responses. Charges in USD use reported usage and the pricing tier of the model that served each request, including fallback responses. Development time includes tools and feedback. The reported time excludes waits between failed attempts and successful retries when a completion time was observed. The original elapsed time is in the delivery receipt.

## Reproduce a run

The index gives each ZIP's dataset path, byte count and SHA-256. Use `--download` to fetch one ZIP at the indexed revision, place a local copy of `edaarena-results` under `ARTIFACTS_DIR`, or pass a ZIP with `--archive`. In the framework checkout, these commands extract one delivery and recompute the leaderboard. [Dataset](https://huggingface.co/datasets/EDAArena/edaarena-results) · [Framework setup](https://github.com/EDAArena/framework#install)

```sh
edaarena delivery iccad24a gpt-6.3-astra --download --extract runs/astra-cost
edaarena leaderboard
```

| Archive path | Contents |
| --- | --- |
| `manifest.json` | Run identity, member sizes and SHA-256 checksums |
| `trajectory/prompt.md` | Task instructions given during development |
| `trajectory/trajectory.json` | Ordered interactions, tool calls, results and context compactions |
| `trajectory/session.jsonl` | Client event types and relative times |
| `requests/` | Request timing, model IDs, usage, prices per million tokens and charges |
| `submission/` | Frozen solver and helpers for runs with a submitted program |
| `evaluation/result.json` | Field-independent measurements accepted by `edaarena leaderboard` |
| `evaluation/receipt.json` | Run status, submission digest, case totals and time records |
| `evaluation/cases/<case>/` | Verdict, runtime and saved answers for each execution mode |
| `environment/environment.json` | Development settings, replay image digests and task data locks |

Each `runtime.json` identifies the output ZIP for each mode with a recorded answer. Extract that ZIP into an empty directory to use it with `edaarena replay`. Single-thread and eight-thread runs have separate entries. Terminated runs retain the recorded verdict. A missing submission has `submitted: false`. The hardware Trojan detection task publishes predictions and execution records per design and reports detection and localization points at task level. [Task rule](../../tasks/iccad2025a/scoring.json)

## Historical execution and replay

The selected solvers for [global routing](../../tasks/ispd2024_gr/README.md), [dual-output LUT mapping](../../tasks/cpipc2025_p04/README.md) and [SoC floorplanning](../../tasks/iccad2026c/README.md) were developed under the revised rules. The other runs predate clarifications to timing and, where applicable, memory limits. The release adds a 43,200-second solver limit on tasks that previously had no hard solver limit. All measured completion times on those tasks fit that limit. Runs stopped before completion retain their original status and a missing duration. [Task-by-task changes](plan.json)

The [incremental timing](../../tasks/tau2015_sta/README.md) solver now receives an input directory named for the design. The historical directory was named for the case and contained the same files. Distribution copies of [placement](../../tasks/iccad2025_pc/README.md) metadata use portable paths. The archives preserve the development instructions and original measurements with private environment and account details redacted.

For a new development session, the local framework links `/work/dev` to the read-only designs in `/devtask`. The original clients generally had a writable working copy. In [Boolean logic regression](../../tasks/iccad2019a/README.md), the original solver called the supplied generator executable directly. The released environment supplies a query client with the same command and file formats. Calls run under a separate user within the same resource limits. The study retains the original measurements.

The [dual-output LUT mapping](../../tasks/cpipc2025_p04/README.md) and [useful clock skew](../../tasks/iccad2026d/README.md) development environments include the accelerated checks available to the agents. Final evaluation and answer replay use the standard judges. Solver time and judge time are recorded separately.

For [post-placement buffering and sizing](../../tasks/ispd2026_bns/README.md), pass `--submission <extracted-delivery>/submission` to `edaarena replay` so the judge can check the original program alongside the saved outputs.

## Index checks

Each `result` is a file path and a JSON Pointer. The `result_sha256` field covers the complete record, including contest results and ranks. The archive stores the same record without the field-dependent `contest`, `rank` and `samples` entries. JSON record checksums use UTF-8 and Python's `json.dumps(record, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)`.

Run `python3 evaluations/render.py --check` in the benchmark checkout to verify the links and tables. Run it without `--check` to refresh the Markdown tables and CSV. [Study plan](plan.json) · [Display precision](tables.json) · [Renderer](../render.py)
