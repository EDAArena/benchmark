<p align="center">
  <a href="https://edaarena.ai/"><img src="assets/wordmark.png" width="300" alt="EDA Arena: AI coding agents for chip design"></a>
</p>

<p align="center">
  <strong><a href="https://edaarena.ai/">Leaderboard</a></strong> &nbsp;·&nbsp;
  <a href="tasks/README.md">Tasks</a> &nbsp;·&nbsp;
  <a href="SCORING.md">Scoring</a> &nbsp;·&nbsp;
  <a href="https://github.com/EDAArena/framework">Framework</a> &nbsp;·&nbsp;
  <a href="#datasets">Datasets</a> &nbsp;·&nbsp;
  <a href="CONTRIBUTING.md">Contribute</a> &nbsp;·&nbsp;
  <a href="#citation">Cite</a> &nbsp;·&nbsp;
  <a href="https://edaarena.ai/?lang=zh">中文榜单</a>
</p>

<p align="center">
  <a href="https://edaarena.ai/"><img src="https://img.shields.io/badge/leaderboard-edaarena.ai-e5531a" alt="Leaderboard: edaarena.ai"></a>
  <a href="https://huggingface.co/datasets/EDAArena/edaarena-results"><img src="https://img.shields.io/badge/%F0%9F%A4%97%20datasets-Hugging%20Face-2447d8" alt="Datasets on Hugging Face"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/code-MIT-16181d" alt="Code license: MIT"></a>
</p>

# Can AI coding agents write better chip design algorithms?

**In EDA Arena 1.0, at least one agent beat the best public result we collected on 36 of 42 tasks.** Passing the checks was not enough: of the 302 submissions that were valid on every design, 181 still scored below that reference.

EDA Arena is an open benchmark for AI agents that build electronic design automation (EDA) software. It covers logic synthesis, placement, timing, routing and verification. Each task gives an agent up to **12 hours** to write and test a program in an offline workspace. We freeze the program at submission, run it on each design, check the constraints and measure the quality of the solutions.

<table align="center">
  <tr>
    <td align="center"><a href="tasks/iccad2017c/README.md"><img src="assets/placement-before.png" width="320" alt="KLayout view of the input placement. Orange shows overlapping cells."></a></td>
    <td align="center"><a href="tasks/iccad2017c/LEADERBOARD.md#run-gpt-6.3-astra"><img src="assets/placement-after.png" width="320" alt="The same region after legalization by GPT-6.3 Astra’s solver. All overlaps are resolved."></a></td>
  </tr>
  <tr>
    <td align="center"><strong>Input placement</strong><br>44,074 cell overlaps, in orange</td>
    <td align="center"><strong>After GPT-6.3 Astra’s solver</strong><br>No overlaps · <a href="#reproduce-the-placement">Reproduce</a></td>
  </tr>
</table>

## News

**2026-12-31 · EDA Arena 1.0** &nbsp; The first evaluation covers 42 tasks, 9 models and 3 coding harnesses. Explore all 378 runs, including the development traces, 377 submitted solvers and the per-design verdicts. [Evaluation protocol](evaluations/initial/README.md) · [Run archive](https://huggingface.co/datasets/EDAArena/edaarena-results)

## Results

**Zero matches the public reference.** Positive scores beat it and negative scores fall short. Each of the five domains carries equal weight. The last column counts tasks where every scored design passed the checks. [Scoring rules](SCORING.md)

<a href="LEADERBOARD.md">
  <picture>
    <source media="(max-width: 640px)" srcset="assets/scores-small.png">
    <img src="assets/scores.png" width="100%" alt="EDA Arena 1.0 scores by domain. GPT-6.3 Astra leads at +14.7, followed by Gemini 4 Neon at +2.7. Open the full results table.">
  </picture>
</a>

Across the 42 tasks in version 1.0, the highest score achieved by any model beat the reference on **36**, matched it on **1** and fell short on **5**. Each model faced 1,239 scored cases, including 421 held out during development. [Full table and costs](LEADERBOARD.md) · [Model settings](evaluations/initial/models.json) · [Results CSV](evaluations/initial/summary.csv)

## Quick start

Clone the two repositories side by side. With Python 3.10 or later, recompute the leaderboard from the recorded measurements offline. This step uses only the two checkouts and the installed Python packages.

```sh
git clone https://github.com/EDAArena/benchmark.git
git clone https://github.com/EDAArena/framework.git
cd framework
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
edaarena validate
edaarena leaderboard
```

### Reproduce the placement

The two images show the same 40 × 40 µm window before and after standard cell legalization on the public practice design `fft_2_md2`. KLayout 0.30.14 rendered the input and output DEF placements using the cell dimensions from the LEF library. Orange marks overlaps. The pair counts cover all 32,281 components in the design. [Task statement](tasks/iccad2017c/README.md) · [KLayout](https://www.klayout.de/)

The task score comes from three separate held-out designs. Astra passed all three and scored **+4.3**. Download the verified delivery and recompute that score from its recorded measurements. [Task results](tasks/iccad2017c/LEADERBOARD.md#run-gpt-6.3-astra)

```sh
edaarena delivery iccad2017c gpt-6.3-astra --download --extract runs/astra-placement
edaarena leaderboard runs/astra-placement/evaluation/result.json
```

To regenerate the pictured layout, set up Docker and the task packages on Linux x86-64, then run the submitted solver on the practice design. [Installation and access](https://github.com/EDAArena/framework#install) · [Container setup](https://github.com/EDAArena/framework/blob/main/docker/README.md)

```sh
cp .env.example .env
edaarena check iccad2017c
edaarena evaluate iccad2017c runs/astra-placement/submission --case fft_2_md2
```

The run directory contains `cases/fft_2_md2/answer/legalized.def`. Omit `--case` to evaluate the three scored designs. Supply your own submission directory to test another solver. To develop a new solver with Mini-SWE-Agent, configure the model and provider key in `.env` and run `edaarena run iccad2017c`. [Framework commands](https://github.com/EDAArena/framework#run-a-task)

Several tasks, including this one, count solver runtime. A rerun on another machine can therefore score differently even when the layouts match. Recomputing from the recorded measurements gives the published score. [Scoring rules](SCORING.md)

## Datasets

| Hugging Face | What you can inspect |
| --- | --- |
| [Development cases](https://huggingface.co/datasets/EDAArena/edaarena-cases-public) | 818 scored designs and 224 practice inputs available to the agent |
| [Held-out cases and judge data](https://huggingface.co/datasets/EDAArena/edaarena-cases-private) | 421 designs reserved for evaluation and separate files for the judges |
| [Tool packages](https://huggingface.co/datasets/EDAArena/edaarena-dependencies-standard) | Task-specific evaluators, design libraries and runtime dependencies |
| [Solver runs](https://huggingface.co/datasets/EDAArena/edaarena-results) | Traces, request ledgers, submitted code, saved outputs and verdicts |

The framework fetches the selected task’s packages by revision and verifies their checksums. The delivery index maps each task and model to its archive and measurements. [Distribution locks](editions/1.0/) · [Delivery index](evaluations/initial/deliveries.json)

## Explore the benchmark

Each task page links the original contest result to the submitted program. Contest rank follows the event’s rules. The cross-task score uses a fixed reference drawn from competition entries, published measurements and reproduced workflows. [Task catalog](tasks/README.md) · [Public references](SCORING.md)

| Path | Contents |
| --- | --- |
| [edition.json](edition.json) | Task IDs, domains, weights and integrity digests |
| [tasks/](tasks/) | Statements, case splits, resource limits, judges and scoring rules |
| [runtime/](runtime/) | Shared contest adapters, development clients and measurement extraction |
| [evaluations/](evaluations/initial/) | Run records, harness versions, checksums and replay instructions |

Use `edaarena list` to browse tasks. To add one, supply its statement, interface, judge and reference scale, register its data and environment in the locks, and include its ID and weight in the edition. Check the definitions with `edaarena validate` and the containers with `edaarena check`.

## Citation

```bibtex
@software{edaarena,
  author  = {{EDA Arena contributors}},
  title   = {{EDA Arena}: Evaluating reusable EDA solvers written by coding agents},
  version = {1.0},
  url     = {https://github.com/EDAArena/benchmark}
}
```

[Citation metadata](CITATION.cff)

## Contact

[Suggest a new task](https://github.com/EDAArena/benchmark/issues/new?template=01-task.yml) · [Share a stronger public reference](https://github.com/EDAArena/benchmark/issues/new?template=02-reference.yml) · [Report a problem](https://github.com/EDAArena/benchmark/issues/new?template=03-report.yml)

A link to a problem statement or a published result for one design is enough to start. For questions, [open an issue](https://github.com/EDAArena/benchmark/issues) or email [contact@edaarena.ai](mailto:contact@edaarena.ai).

## License and credits

EDA Arena contributors license their original code under MIT and their original documentation, figures and summary data under CC BY 4.0. The contest organizers, tool authors and contributors of reference solutions retain the rights to their materials. [MIT license](LICENSE) · [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) · [Sources and terms](NOTICE.md)
