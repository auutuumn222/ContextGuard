"""Report serialization, aggregations and matched split comparisons."""
from collections import Counter
import csv
import json
from math import ceil
from pathlib import Path

from .metrics import METRICS


def rate(values) -> dict:
    present = [value for value in values if value is not None]
    return {"value": sum(present) / len(present) if present else None, "n": len(present)}


def aggregate(rows: list[dict], replays: list[dict]) -> dict:
    metrics = {name: rate(row["metrics"][name] for row in rows) for name in METRICS}
    latency = sorted(row["result"]["latency_ms"] for row in rows)
    metrics["mean_latency_ms"] = rate(latency)
    metrics["p95_latency_ms"] = {"value": latency[ceil(len(latency) * .95) - 1] if latency else None,
                                 "n": len(latency)}
    usage = [row["result"]["token_usage"] for row in rows if row["result"]["token_usage"] is not None]
    metrics["token_usage"] = {"value": {field: sum(tokens[field] for tokens in usage)
                                       for field in ("prompt_tokens", "completion_tokens", "total_tokens")}
                                      if usage else None, "n": len(usage)}
    by_id = {row["case_id"]: row for row in rows}
    observations = {}
    for pair in replays:
        ids = pair["before_case_id"], pair["after_case_id"]
        if all(cid in by_id for cid in ids):
            observations[pair["replay_id"]] = all(replay_pass(by_id[cid]) for cid in ids)
    metrics["regression_pass_rate"] = rate(observations.values())
    return {"case_count": len(rows), "metrics": metrics, "regression_pairs": observations,
            "failure_counts": dict(sorted(Counter(f for row in rows for f in row["failures"]).items()))}


def replay_pass(row: dict) -> bool:
    metrics = row["metrics"]
    return (not row["failures"] and all(metrics[name] == 1 for name in (
        "answer_accuracy", "temporal_accuracy", "citation_recall", "citation_precision",
        "expected_action_accuracy",
    )))


def persist(output: Path, summary: dict, rows: list[dict]) -> None:
    output.mkdir(parents=True, exist_ok=False)
    with (output / "cases.jsonl").open("w", encoding="utf-8", newline="\n") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    with (output / "cases.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=[
            "case_id", "category", "snapshot_id", "expected_status", "actual_status",
            *METRICS, "latency_ms", "prompt_tokens", "completion_tokens", "total_tokens",
            "error_reason", "failures",
        ])
        writer.writeheader()
        for row in rows:
            observation = row["observation"]
            result = row["result"]
            tokens = result["token_usage"] or {}
            writer.writerow({
                **{name: row[name] for name in ("case_id", "category", "snapshot_id", "expected_status")},
                "actual_status": observation["response"]["status"] if observation else "N/A",
                **{key: "N/A" if value is None else value for key, value in row["metrics"].items()},
                "latency_ms": result["latency_ms"], **dict.fromkeys(
                    ("prompt_tokens", "completion_tokens", "total_tokens"), "N/A"), **tokens,
                "error_reason": result["error_reason"], "failures": "|".join(row["failures"]),
            })
    queue = {row["case_id"]: row["review"] for row in rows if row["review"] is not None}
    if queue:
        (output / "reviews.json").write_text(json.dumps(queue, ensure_ascii=False, indent=2) + "\n",
                                             encoding="utf-8")

    (output / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
                                         encoding="utf-8")


def compare(directories: list[Path]) -> dict:
    if len(directories) < 2:
        raise ValueError("comparison requires at least two runs")
    runs = [json.loads((path / "summary.json").read_text(encoding="utf-8")) for path in directories]
    baseline = runs[0]
    keys = ("dataset_version", "split", "split_sha256", "sidecar_sha256", "knowledge_snapshots",
            "mode", "case_ids", "evaluator_version")
    for run in runs[1:]:
        if any(run["configuration"].get(key) != baseline["configuration"].get(key) for key in keys):
            raise ValueError("runs must share split, exact assets, snapshots and provenance mode")
    output = []
    for path, run in zip(directories, runs, strict=True):
        sections = {"overall": run["overall"], **run["by_category"]}
        reports = {"overall": baseline["overall"], **baseline["by_category"]}
        comparisons = {}
        for section, report in sections.items():
            comparisons[section] = {}
            for name, metric in report["metrics"].items():
                ref = reports[section]["metrics"][name]
                value, base = metric["value"], ref["value"]
                delta = (value - base if isinstance(value, (int, float)) and isinstance(base, (int, float))
                         else None)
                comparisons[section][name] = {**metric, "delta_from_first": delta}
        output.append({"directory": str(path), "configuration": run["configuration"], "metrics": comparisons})
    return {"runs": output}
