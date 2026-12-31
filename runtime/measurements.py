"""Convert standard EDA contest verdicts to engineering measurements."""

from math import exp, fsum, isfinite, log, log2
import re


def gate_sizing_cost(metrics, seconds, median_seconds):
    """Apply the contest time penalty only when it can increase the cost."""
    leakage = metrics['leakage_delta_uw']
    tns = metrics['tns_ns']
    slew = metrics['slew_violation_ns']
    load = metrics['load_violation_ff']
    if not all(isfinite(x) for x in (leakage, tns, slew, load, seconds, median_seconds)):
        raise ValueError('Non-finite gate sizing measurement')
    if slew < 0 or load < 0 or seconds <= 0 or median_seconds <= 0:
        raise ValueError('Invalid gate sizing violation or time')
    # Reconstruct the unrounded cost from the same four components as the contest.
    cost = leakage + 10 * abs(tns) + 20 * slew + 20 * load
    factor = 6 + max(-5, log2(seconds) - log2(median_seconds))
    return max(cost, cost * factor)



def metrics(row):
    detail = row.get("detail")
    result = dict(row.get("objectives") or {})
    if isinstance(detail, dict):
        result = {**detail, **result, **(detail.get("official_metrics") or {})}
    result["objective"] = row.get("objective")
    return result


def adjusted_cost(rule, values, row, basis):
    if rule == "ispd2006":
        return values["hpwl"] * (1 + values["scaled_overflow_per_bin"] / 100)
    if rule == "ispd2008_gr":
        cost = values["wirelength"]
    else:
        cost = values["objective"]
    if basis is None:
        return cost
    seconds = row["solver_runtime_s"]
    if not isfinite(seconds) or seconds <= 0:
        raise ValueError("Invalid solver time")
    if rule == "tau2015_sta":
        def factor(value, bounds):
            lo, hi = bounds
            clipped = min(hi, max(lo, value))
            return (hi - clipped) / (hi - lo) if hi > lo else 1.0

        runtime = factor(seconds, basis["seconds"])
        memory = factor(row["solver_peak_memory_bytes"], basis["bytes"])
        return cost * (70 + 20 * runtime + 10 * memory) / 100
    median = basis["medianSeconds"]
    if rule == "iccad24c":
        return gate_sizing_cost(values, seconds, median)
    if rule == "iccad26c":
        cost = exp(2 * values["soft_violation_ratio"])
        cost *= (values["hpwl"] / basis["hpwl"] + values["bbox_area"] / basis["area"]) / 2
        return min(cost * max(0.7, (seconds / median) ** 0.3), 10 - 1e-6)
    if rule == "iccad2019b":
        return cost * (1 + 0.01 * log2(seconds / median))
    if rule == "iccad23b":
        return cost * (1 + min(0.1, max(-0.1, 0.02 * log2(seconds / median))))
    rate, bound = {
        "iccad2017c": (0.05, 0.2),
        "ispd2008_gr": (0.04, 0.1),
        "ispd24_gr": (0.02, 0.2),
    }[rule]
    penalty = rate * (log2(seconds) - log2(median))
    adjusted = cost * (1 + min(bound, max(-bound, penalty)))
    if rule == "ispd2008_gr":
        return [values["total_overflow"], adjusted]
    return adjusted


def clock_points(values):
    original = values["original_timing"]

    def improvement(phase, corner):
        return sum(1 - values[f"{phase}_{name}"] / original[corner][name] for name in ("tns", "wns"))

    return fsum((0.5 * improvement("setup", "ss"), 0.25 * improvement("hold", "ff"),
                 0.25 * (1 - values["area"] / values["ori_area"])))


def placement(values, row):
    fields = "hpwl", "power", "tns_abs"
    if all(key in values for key in fields):
        return [values[key] for key in fields]
    match = re.search(r"\| hpwl=([\d.eE+\-]+) power=([\d.eE+\-]+) tns=([\d.eE+\-]+) \|", row["detail"])
    if not match:
        raise ValueError("Missing placement measurements")
    return [abs(float(v)) for v in match.groups()]


def reading(spec, scale, row):
    method = scale["method"]
    if row["status"] != "VALID":
        if "failureCost" in scale:
            return scale["failureCost"]
        if method == "savings" or "caseFloor" in scale or spec.get("timed_cost") == "tau2015_sta":
            return 0
        return None

    values = metrics(row)
    if "resources" in scale:
        basis = scale["resources"][row["case_id"]]
        return adjusted_cost(spec["timed_cost"], values, row, basis)
    if method == "frontier":
        return [[p["level"], p["area"]] for p in values["points"]["pareto_frontier"]]
    if method == "mapping":
        return [values["logic_depth"], values["lut_count"]]
    if method == "placement":
        return placement(values, row)
    if method == "atpg":
        return [values["detected"], values["faults_total"], values["vectors"]]
    task = spec["task_id"]
    if task == "iccad2026d":
        return clock_points(values)
    if task == "ispd2026_bns":
        return values["s_ppa"]
    if task == "iccad2021b":
        return max(0, row["objective"])
    if task in ("cpipc2024_p03", "cpipc2025_p01"):
        seconds = row["solver_runtime_s"]
        if not 0 <= seconds <= spec["limits"]["time_s"]:
            raise ValueError("Invalid solver time for timed case cost")
        return row["objective"] * (1 + 0.2 * seconds / 3600)
    return row["objective"]


def paired_times(row):
    if row["status"] != "VALID" or metrics(row)["diff_markers"] != 0:
        return None
    times = []
    runs = row["solver_runs"]
    if runs["single_thread"].get("output_sha256") != row.get("output_sha256"):
        return None
    for mode, expected in (("single_thread", 1), ("eight_thread", 8)):
        run = runs[mode]
        observed = run.get("solver_processes") or {}
        if (run["status"] != "VALID" or run["objective"] != 0 or not run.get("output_sha256")
                or observed.get("compliant") is not True or observed["processes_started"] != 1
                or observed["peak_threads_observed"] != expected or not run.get("solver_runtime_s")):
            return None
        times.append(run["solver_runtime_s"])
    return times


def trace_time(rows, mode):
    runs = [row["solver_runs"][mode] for row in rows]
    if any(run["status"] != "VALID" or metrics(run)["diff_pieces"] > 0
           or run["solver_processes"]["compliant"] is False for run in runs):
        return None, False
    if any(run["solver_processes"]["compliant"] is not True or run["solver_runtime_s"] <= 0 for run in runs):
        raise ValueError("Incomplete trace measurements")
    elapsed = round(sum(run["solver_runtime_s"] for run in runs), 6)
    return elapsed, all(run["solver_processes"]["peak_threads_observed"] == 1 for run in runs)


def measurements(spec, scale, rows):
    """Rows are complete, in evaluation order. Only confirmed solver failures receive a penalty."""
    method = scale["method"]
    rule = spec.get("scoring_method")
    valid = [metrics(row) for row in rows if row["status"] == "VALID"]
    if method == "trace":
        quality = sum(max(0, 20 - value["diff_pieces"]) for value in valid)
        serial = parallel = None
        if quality == 20 * len(rows):
            serial, _ = trace_time(rows, "single_thread")
            parallel, serial_only = trace_time(rows, "eight_thread")
            if serial_only:
                parallel = serial
        return {"values": [quality, serial, parallel]}
    if rule == "cpipc25_lut_cost":
        ratios = [max(0.7, 1 + (v["base_cost"] - v["cost"]) / v["base_cost"]) for v in valid]
        ratios.extend([0.6] * (len(rows) - len(valid)))
        return {"values": 100 * exp(fsum(map(log, ratios)) / len(rows))}
    if rule == "cpipc23_pattern_matching":
        return {"values": fsum(max(0, 10 - v["diff_markers"]) for v in valid),
                "pairedTimes": [paired_times(row) for row in rows]}
    if method == "points":
        return {"values": fsum(v["objective"] for v in valid)}
    return {"values": [reading(spec, scale, row) for row in rows]}
