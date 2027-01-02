# Contributing to EDA Arena

| Issue form | What to share |
| --- | --- |
| [Suggest a new task](https://github.com/EDAArena/benchmark/issues/new?template=01-task.yml) | Share a problem link or the contest name, year and track. A short description works for an original idea. |
| [Share a stronger public reference](https://github.com/EDAArena/benchmark/issues/new?template=02-reference.yml) | Name the task and cite a result for a single design or the whole task. A paper title, table and row are enough. |
| [Report a problem](https://github.com/EDAArena/benchmark/issues/new?template=03-report.yml) | Identify the page, file or command. Describe what happened and what you expected. For a specific run, include the task, model and case if known. |

## What makes a good task?

We look for problems where one solver handles multiple designs, a checker verifies the constraints, and a measurable objective distinguishes valid solutions. Describe the solver’s inputs and outputs. Link to test designs, a checker and existing results if available. [Task catalog](tasks/README.md)

## How we compare reference results

Each edition fixes a public reference for each task. We consider contest entries, published measurements and results from open-source or commercial tools. For your own runs, include the tool version, command and report when available.

We compare results under the task’s engineering objective. Raw values and units help us check the improvement. Note any differences in inputs, constraints, checker, hardware or time limits. For joint objectives, report measurements from the **same solution**. In incremental placement, we compare wirelength, power and timing for one output layout against the same initial placement. [Placement task](tasks/iccad2025_pc/README.md) · [Scoring rules](SCORING.md)

## Open a pull request

You can submit a patch directly. Open pull requests here for tasks, judges, reference data and documentation. Send changes to the CLI and execution environment to the [framework repository](https://github.com/EDAArena/framework). For the interactive leaderboard, use the [website repository](https://github.com/EDAArena/website).

Describe the change and how you checked it. For a judge or scoring fix, include a small case with the verdict or measurement before and after the change.

After installing the framework, run the checks relevant to your change from the benchmark repository root. [Quick start](README.md#quick-start)

| What to check | Command |
| --- | --- |
| Task definitions, case interfaces and reference scores | `edaarena validate --benchmark .` |
| Published scores from recorded measurements | `edaarena leaderboard --benchmark .` |
| Generated tables and links | `python3 evaluations/render.py --check` |

Credit the source of any third-party material and include its license or link to the original terms. [Sources and licenses](NOTICE.md)

For questions, [open an issue](https://github.com/EDAArena/benchmark/issues) or email [contact@edaarena.ai](mailto:contact@edaarena.ai).
