# EDA Arena 1.0

EDA Arena evaluates an agent's ability to develop an EDA solver under a time budget. The same frozen program runs on multiple designs. Each task defines physical constraints, an optimization objective and its original competition rules.

[Leaderboard](LEADERBOARD.md) · [Tasks](tasks/README.md) · [Scoring](SCORING.md) · [Deliveries](evaluations/initial/) · [Framework](https://github.com/EDAArena/framework) · [Website](https://edaarena.ai/)

## Reproduce the leaderboard

The first evaluation used a 12-hour offline development budget per task. Each score measures the solver against a fixed public reference. Zero matches the reference. Task tables also report the original contest metric and rank. [Results CSV](evaluations/initial/summary.csv) · [Model configurations](evaluations/initial/models.json)

Run `edaarena leaderboard` in the framework checkout to recompute the table from the measurements in this repository. Each indexed delivery includes the development trace, request ledger, submitted solver when available, and recorded outputs for both public and held-out designs. [Delivery index and replay instructions](evaluations/initial/README.md) · [Solver deliveries on Hugging Face](https://huggingface.co/datasets/tsbthu/edaarena-results)

## Explore the tasks

The task catalog links each statement to its scoring rule and judge. Install the framework alongside this repository and run these commands from the framework directory. [Installation](https://github.com/EDAArena/framework#install)

```sh
edaarena list
edaarena validate
```

`validate` checks the task definitions, environment locks, input interfaces and reference scores using the two checkouts.

## Run a solver

Configure access to the datasets and Docker images in the framework, then check the environment and evaluate a local solver on one design.

```sh
edaarena check iccad24a
edaarena evaluate iccad24a ./my-solver --case design1
```

Omit `--case` to score the complete task. To develop a solver with an agent, set the model and provider key in the framework's `.env` and run `edaarena run iccad24a`. For this task, the judge checks equivalence and measures cost on each scored input. [Task statement](tasks/iccad24a/README.md) · [Docker setup](https://github.com/EDAArena/framework/blob/main/docker/README.md)

## Repository layout

| Path | Contents |
| --- | --- |
| [edition.json](edition.json) | Edition, ordered task IDs, domains, weights and integrity digests |
| [tasks/](tasks/) | Per-task statement, judge, environment and scoring scale |
| [runtime/](runtime/) | Shared contest adapters, development clients and measurement extraction |
| [editions/1.0/](editions/1.0/) | Image digests, dataset revisions and package checksums |
| [evaluations/](evaluations/) | Study plans, results, delivery checksums and table renderer |

Each task's `task.yaml` declares its command, resource limits and case split. The data manifest determines which designs count towards the result. Development designs can be scored or practice-only. Held-out inputs are provided to the frozen solver one design at a time. Reference files used by judges have their own access scope.

The edition selects tasks by ID. To add a task, provide its files and reference scale, declare the data and environment in the locks, and add its entry and weight to the edition. Use `edaarena validate` to check the resulting scope and `edaarena check` to exercise its containers.
