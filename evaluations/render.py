"""Check the selected run index and render the current edition's task pages."""

import argparse
import csv
from io import StringIO
from math import fsum
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
import json
from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[1]
SITE = "https://edaarena.ai/#tasks"
DOMAIN_NAMES = {
    "逻辑综合与工艺映射": "Logic synthesis and technology mapping",
    "划分与布局": "Partitioning and placement",
    "时钟、时序与功耗": "Clocking, timing and power",
    "布线与互连": "Routing and interconnect",
    "验证与测试": "Verification and test",
}


def read(path):
    return json.loads(path.read_bytes())


def result_digest(result):
    data = json.dumps(result, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return sha256(data.encode("utf-8")).hexdigest()


def checked_runs(folder, plan, models):
    path = folder / "deliveries.json"
    manifest = read(path)
    if manifest["evaluation"] != folder.name or manifest["version"] != plan["version"]:
        raise ValueError("The run index belongs to a different evaluation")
    dataset = manifest["dataset"]
    if dataset["name"] != "edaarena-results" or dataset["repo_type"] != "dataset":
        raise ValueError("Invalid result dataset")
    prefix = None
    if "revision" in dataset:
        if (not re.fullmatch("[0-9a-f]{40}", dataset["revision"])
                or not re.fullmatch("[A-Za-z0-9_-]+", dataset.get("namespace", ""))):
            raise ValueError("Invalid dataset revision")
        prefix = (f"https://huggingface.co/datasets/{dataset['namespace']}/{dataset['name']}"
                  f"/resolve/{dataset['revision']}/")
    lines = record_lines(path, "result")
    runs, sums = {}, set()
    for run in manifest["runs"]:
        task, model = key = run["task"], run["model"]
        if key in runs or type(run["repeat"]) is not int or run["repeat"] != plan["repeat"]:
            raise ValueError(f"Expected a single selected run for {key}")
        entry = run["archive"]
        name = f"{plan['version']}/{folder.name}/{task}/{model}/{run['repeat']}/delivery.zip"
        if (entry["path"] != name or type(entry["bytes"]) is not int or entry["bytes"] <= 0
                or not re.fullmatch("[0-9a-f]{64}", entry["sha256"]) or entry["sha256"] in sums):
            raise ValueError(f"Invalid delivery for {name}")
        sums.add(entry["sha256"])
        runs[key] = dict(run, line=lines[run["result"]], url=prefix + name if prefix else None)
    expected = {(task, model) for task in plan["tasks"] for model in models}
    if runs.keys() != expected:
        raise ValueError(f"Run index and plan differ at {runs.keys() ^ expected}")
    return runs


def record_lines(path, key):
    """Find the GitHub line anchor for each record, including multiline JSON."""
    lines = {}
    pattern = re.compile(rf'"{key}"\s*:\s*"([^"]+)"')
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if '"reference":' in line:
            lines.setdefault("reference", number)
        for match in pattern.finditer(line):
            lines[match.group(1)] = number
    return lines


def number(value, digits, scientific=False):
    if value is None:
        return "—"
    raw = Decimal(str(value))
    if raw and abs(raw) < Decimal("0.5").scaleb(-digits):
        digits, scientific = 1, True
    if scientific:
        mantissa, exponent = f"{raw:.{digits}e}".split("e")
        return f"{mantissa.replace('-', '−')}×10<sup>{int(exponent)}</sup>"
    rounded = raw.quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP)
    return f"{rounded:,f}".replace("-", "−")


def checked_results(path, plan, models, runs):
    task = path.stem
    data = read(path)
    results = data["results"]
    if len(results) != len(models) or {row["model"] for row in results} != models.keys():
        raise ValueError(f"Unexpected model roster for {task}")
    for position, row in enumerate(results):
        run = runs[task, row["model"]]
        if (row["task"] != task or not row["complete"] or row["version"] != plan["version"]
                or row["edition_sha256"] != plan["edition_sha256"]
                or run["result"] != f"results/{path.name}#/results/{position}"
                or run["result_sha256"] != result_digest(row) or type(run["submitted"]) is not bool
                or (not run["submitted"] and row["valid"])):
            raise ValueError(f"Run index and public result disagree for {task}/{row['model']}")
    return data


def task_page(path, title, data, models, runs, display):
    task = path.stem
    lines = record_lines(path, "model")
    base = f"../../evaluations/{path.parent.parent.name}"
    direction = "↓" if data["direction"] == "min" else "↑"
    if display.get("unit"):
        direction += " (" + display["unit"] + ")"
    table = [
        f"# {title}", "",
        f"[Statement](README.md) · [Judge](judge/) · [Scoring](scoring.json) · [Run index]({base}/) · "
        f"[All tasks](../README.md) · [Interactive results]({SITE}/result/{task})", "",
        "Rank follows the contest rules. The relative score measures improvement over the "
        "[public reference](../../SCORING.md).", "",
        f"| Rank | Model | Contest result {direction} | Relative score | Valid cases | Data |",
        "| ---: | --- | ---: | ---: | ---: | --- |",
    ]
    ref = data["reference"]
    results = data["results"]
    cases = results[0]["cases"]
    reference_valid = sum(r["status"] == "VALID" for r in ref["samples"]) if "samples" in ref else None
    rows = results + [dict(model="reference", contest=ref, score=0, valid=reference_valid)]
    names = models | {"reference": "Public reference"}
    for row in sorted(rows, key=lambda r: (r["contest"]["rank"] or float("inf"), names[r["model"]].lower())):
        model = row["model"]
        label = names[model]
        contest = row["contest"]
        value = contest["value"]
        scientific = value is not None and abs(value) >= display.get("scientific_at", float("inf"))
        digits = display["mantissa_decimals"] if scientific else display["contest_decimals"]
        native = number(value, digits, scientific)
        score = ("+" if row["score"] > 0 else "") + number(row["score"], display["score_decimals"])
        links = [f"[Scores]({base}/results/{path.name}#L{lines[model]})"]
        if model != "reference":
            run = runs[task, model]
            label = f'<a name="run-{model}"></a>[{label}]({SITE}/result/{task}/{model})'
            if not run["submitted"]:
                label += " (no submission)"
            links.append(f"[Run info]({base}/deliveries.json#L{run['line']})")
            if run["url"]:
                links.append(f"[ZIP]({run['url']})")
        valid = "—" if row["valid"] is None else f"{row['valid']} / {cases}"
        table.append(f"| {contest['rank'] or '—'} | {label} | {native} | {score} | {valid} | {' · '.join(links)} |")
    if display["conditional_reference"]:
        table.extend(["", "The reference was measured under different conditions."])
    return "\n".join(table) + "\n"


def overall(folder, plan, roster, records):
    board = read(folder / "leaderboard.json")
    by_id = {model["id"]: model for model in roster}
    if (board["version"] != plan["version"] or board["tasks"] != plan["tasks"]
            or [r["model"] for r in board["rankings"]] != list(by_id)):
        raise ValueError("Leaderboard and evaluation roster disagree")
    study = f"evaluations/{folder.name}"
    lines = [
        f"# EDA Arena {plan['version']} leaderboard", "",
        f"Each model had {plan['development_seconds'] / 3600:g} hours per task to develop a solver offline. "
        "**Zero matches the public reference.** A positive score is above the reference and a negative score "
        "is below it. Each domain contributes equally to the overall score.", "",
        f"[Task results](tasks/README.md) · [Scoring](SCORING.md) · [Run index]({study}/) · "
        f"[CSV]({study}/summary.csv) · [Interactive leaderboard](https://edaarena.ai/)", "",
        "| Rank | Model | Harness | Score | All cases valid | Development (h) | Cost (USD) |",
        "| ---: | --- | --- | ---: | ---: | ---: | ---: |",
    ]
    stream = StringIO()
    writer = csv.writer(stream, lineterminator="\n")
    writer.writerow(["model", "harness", "cli", "rank", "overall_score", "task", "score", "relative_rank",
                     "contest_result", "contest_rank", "valid", "cases", "solver_seconds", "development_seconds",
                     "requests", "input_tokens", "cached_input_tokens", "cache_write_tokens", "output_tokens", "cost_usd"])
    for row in board["rankings"]:
        model = by_id[row["model"]]
        items = [r for r in records if r["model"] == row["model"]]
        if len(items) != len(plan["tasks"]):
            raise ValueError("Missing task for " + row["model"])
        full = sum(r["valid"] == r["cases"] for r in items)
        hours = fsum(r["development"]["seconds"] for r in items) / 3600
        costs = [r["development"]["usage"]["cost_usd"] for r in items]
        price = number(fsum(costs), 0) if None not in costs else ""
        score = ("+" if row["score"] > 0 else "") + number(row["score"], 1)
        lines.append(f"| {row['rank']} | {model['name']} | {model['harness']} {model['cli']} | {score} | "
                     f"{full} / {len(items)} | {number(hours, 0)} | {price} |")
        for item in items:
            dev = item["development"]
            usage = dev["usage"]
            writer.writerow([row["model"], model["harness"], model["cli"], row["rank"], row["score"], item["task"],
                             item["score"], item["rank"], item["contest"]["value"], item["contest"]["rank"],
                             item["valid"], item["cases"], item["solver_seconds"], dev["seconds"], usage["requests"],
                             usage["input_tokens"], usage["cached_input_tokens"], usage["cache_write_tokens"],
                             usage["output_tokens"], usage["cost_usd"]])
    lines.extend(["", "Development time and charges are totals across tasks. "
                  "Run `edaarena leaderboard` in the framework checkout to recompute the scores. "
                  f"[Model configurations]({study}/models.json) · [Framework](https://github.com/EDAArena/framework)"])
    return {ROOT / "LEADERBOARD.md": "\n".join(lines) + "\n", folder / "summary.csv": stream.getvalue()}


def pages():
    edition = read(ROOT / "edition.json")
    folder = ROOT / "evaluations" / edition.get("evaluation", "initial")
    plan = read(folder / "plan.json")
    if (plan["edition_sha256"] != sha256((ROOT / "edition.json").read_bytes()).hexdigest()
            or plan["version"] != edition["version"] or len(set(plan["tasks"])) != len(plan["tasks"])):
        raise ValueError("Evaluation plan does not match this edition")
    roster = read(folder / "models.json")
    models = {m["id"]: m["name"] for m in roster}
    if not models or len(models) != len(roster) or "reference" in models:
        raise ValueError("Expected distinct model configurations")
    runs = checked_runs(folder, plan, models)
    tables = read(folder / "tables.json")
    catalog = [
        f"# EDA Arena {edition['version']} tasks", "",
        f"[Overall leaderboard](../LEADERBOARD.md) · [Run index](../evaluations/{folder.name}/) · "
        f"[Scoring rules](../SCORING.md) · [Explore tasks]({SITE})",
    ]
    output, measured = {}, []
    for domain in edition["domains"]:
        tasks = [t for t in plan["tasks"] if edition["tasks"][t]["domain"] == domain]
        if not tasks:
            continue
        catalog.extend(["", f"## {DOMAIN_NAMES.get(domain, domain)}", "", "| Task | Scoring | Judge | Results |", "| --- | --- | --- | --- |"])
        for task in tasks:
            title = edition["tasks"][task]["title"]
            catalog.append(f"| [{title}]({task}/README.md) | [Rule]({task}/scoring.json) | "
                           f"[Code]({task}/judge/) | [Results]({task}/LEADERBOARD.md) |")
            page = ROOT / "tasks" / task / "LEADERBOARD.md"
            path = folder / "results" / f"{task}.json"
            data = checked_results(path, plan, models, runs)
            measured.extend(data["results"])
            output[page] = task_page(path, title, data, models, runs, tables[task])
    output[ROOT / "tasks" / "README.md"] = "\n".join(catalog) + "\n"
    output.update(overall(folder, plan, roster, measured))
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="check for stale links and tables without writing")
    args = parser.parse_args()
    for path, content in pages().items():
        if args.check:
            if not path.is_file() or path.read_text(encoding="utf-8") != content:
                raise SystemExit(f"Update {path.relative_to(ROOT)} with python3 evaluations/render.py")
        else:
            path.write_text(content, encoding="utf-8")
