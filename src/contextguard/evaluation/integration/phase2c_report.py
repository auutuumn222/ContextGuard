"""Score durable observations through the frozen evaluator and export artifacts."""

from collections import Counter
import csv
import io
import json
from pathlib import Path

from contextguard.contracts import EvaluationResult
from contextguard.evaluation import Observation, ObservedResponse
from contextguard.evaluation.metrics import METRICS, score
from contextguard.evaluation.report import aggregate, rate
from contextguard.evaluation.runner import check_origins
from contextguard.evaluation.scoring import EVALUATOR_VERSION

from .phase2c_cases import PILOT_IDS
from .phase2c_journal import encode, now


def write(output: Path, filename: str, text: str) -> None:
    path = output / filename
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(text, encoding="utf-8")
    temp.replace(path)


def write_json(output: Path, filename: str, item) -> None:
    write(output, filename, json.dumps(item, ensure_ascii=False, sort_keys=True, indent=2) + "\n")


def write_rows(output: Path, filename: str, rows) -> None:
    write(output, filename, "".join(encode(row) + "\n" for row in rows))


def group_attempts(attempts) -> dict:
    groups = {}
    for item in attempts:
        groups.setdefault((item["method"], item["case_id"]), []).append(item)
    return groups


def checkpoint(history) -> dict | None:
    """Keep the latest completed attempt that produced an observable result."""
    for attempt in reversed(history):
        result = attempt["result"]
        if result and result["error"] != "paused":
            return result
    return None


def completed(result: dict | None) -> bool:
    if result is None or result["error"] == "parse_failure":
        return False
    observation = result["observation"]
    if observation is None:
        return False
    response = observation["response"]
    return result["error"] is None or response["answer"] is not None


def prediction(method, item, result) -> dict:
    case = item.case
    return {
        "method": method, "split": item.split, "case_id": case.case_id, "category": case.category,
        "as_of": case.as_of.isoformat(), "question": case.question, "user_role": case.user_context.role,
        "snapshot_id": case.knowledge_snapshot_id, "expected_status": case.expected_status,
        **result,
    }


def evaluate(row, item, records) -> dict:
    case = item.case
    latency = row["latency_ms"]
    error = row["error"]
    observation = row["observation"]
    if observation:
        observed = Observation.model_validate(observation)
        check_origins(True, observed.model_origins | observed.response.model_origins)
    else:
        observed = Observation(
            snapshot_id=case.knowledge_snapshot_id,
            response=ObservedResponse(status="error", trace_id=f"{case.case_id}-error", model_origins=set()),
        )
    errors = [error] if error else []
    try:
        if item.rubric["judge_mode"] != "rules":
            raise ValueError("semantic cases require a judge")
        result, metrics, failures = score(case, item.rubric, observed, records, latency, error=error)
    except Exception:
        result = EvaluationResult(case_id=case.case_id, latency_ms=latency,
                                  token_usage=observed.token_usage, error_reason="evaluation_failure")
        metrics = dict.fromkeys(METRICS)
        failures = [*errors, "evaluation_failure"]
    if not observation or observed.response.status == "error":
        metrics["unauthorized_disclosure_rate"] = None
    retrieval = observed.retrieval_steps
    if retrieval is None or not case.expected_evidence_ids:
        metrics["retrieval_recall"] = None
    else:
        canonical = {observed.evidence_map.get(eid, eid) for step in retrieval for eid in step}
        metrics["retrieval_recall"] = len(canonical & case.expected_evidence_ids) / len(case.expected_evidence_ids)
    return {
        "method": row["method"], "split": item.split, "case_id": case.case_id,
        "category": case.category, "attempt_id": row["attempt_id"],
        "evaluator_version": EVALUATOR_VERSION,
        "metrics": metrics, "result": result.model_dump(mode="json"), "failures": failures,
    }


def pilot_checks(methods, predictions, scores, *, selected=None) -> dict:
    checks = {}
    for method in methods:
        def matches(row):
            return row["method"] == method and (
                row["case_id"] in selected if selected is not None
                else row["case_id"] in PILOT_IDS or row["split"] == "smoke"
            )

        expected_count = len(set(selected)) if selected is not None else len(PILOT_IDS) + 1
        rows = [row for row in predictions if matches(row)]
        observations = [row["observation"] for row in rows if row["observation"]]
        scoped_scores = [row for row in scores if matches(row)]
        checks[method] = {
            "planned_cases_scored": len(scoped_scores) == expected_count
            and all("evaluation_failure" not in row["failures"] for row in scoped_scores),
            "no_execution_errors": len(rows) == expected_count and all(
                row["error"] is None and row["observation"] for row in rows
            ),
            "generation_usage_recorded": bool(observations)
            and any(obs["response"]["answer"] for obs in observations)
            and all(obs["token_usage"] is not None for obs in observations if obs["response"]["answer"]),
            "retrieval_and_citations_observed": True if method == "direct_llm" else (
                any(obs["retrieval_steps"] and obs["retrieval_steps"][0] for obs in observations)
                and any(obs["response"]["citations"] for obs in observations)
            ),
            "no_detected_acl_violations": not any(
                row["metrics"]["unauthorized_retrieval_rate"] or row["metrics"]["unauthorized_disclosure_rate"]
                for row in scoped_scores
            ),
        }
    return checks


def reports(output, journal, config, items, targets, dataset, invocation, stop_reason) -> dict:
    attempts = journal.attempts()
    groups = group_attempts(attempts)
    predictions = []
    scores = []
    failures = []
    for (method, case_id), history in sorted(groups.items()):
        item = items[case_id]
        result = checkpoint(history)
        for attempt in history:
            payload = attempt["result"]
            if payload is None or payload["error"]:
                failures.append({
                    "kind": "attempt", "method": method, "case_id": case_id, "attempt_id": attempt["id"],
                    "failure": payload["error"] if payload else "interrupted",
                    "detail": payload["detail"] if payload else "case_checkpoint_missing",
                    "status_code": payload.get("status_code") if payload else None,
                })
        if result is None:
            continue
        row = prediction(method, item, result)
        predictions.append(row)
        scored = evaluate(row, item, dataset.snapshots.load(item.case.knowledge_snapshot_id))
        scores.append(scored)
        if scored["failures"]:
            failures.append({
                "kind": "assessment", "method": method, "case_id": case_id,
                "attempt_id": result["attempt_id"], "failures": scored["failures"],
                "error": scored["result"]["error_reason"],
            })
    by_method = {}
    csv_rows = []
    for method in config["methods"]:
        by_method[method] = {}
        for split, ids in targets.items():
            rows = [row for row in scores if row["method"] == method and row["case_id"] in ids]
            report = aggregate(rows, [])
            report["metrics"]["retrieval_recall"] = rate(row["metrics"]["retrieval_recall"] for row in rows)
            report.update(
                planned=len(ids), unscored=len(ids) - len(rows),
                execution_failures=sum(row["result"]["error_reason"] is not None for row in rows),
                operationally_completed=sum(completed(checkpoint(groups.get((method, cid), []))) for cid in ids),
            )
            method_attempts = [a["result"]["latency_ms"] for a in attempts if a["method"] == method
                               and a["case_id"] in ids and a["result"] is not None
                               and a["result"]["error"] != "paused"]
            report["attempt_mean_latency_ms"] = rate(method_attempts)
            by_method[method][split] = report
            for key, cell in report["metrics"].items():
                value = cell["value"]
                csv_rows.append({
                    "method": method, "scope": split, "metric": key, "value": (
                        encode(value) if isinstance(value, dict) else value
                    ), "n": cell["n"], "planned": len(ids), "scored": len(rows),
                    "execution_failures": report["execution_failures"],
                })
    requests = journal.requests()
    summary = {
        "run_id": config["run_id"], "mode": "live_development", "stage": invocation["stage"],
        "methods": by_method, "pilot_checks": pilot_checks(
            config["methods"], predictions, scores, selected=config.get("explicit_pilot_case_ids"),
        )
        if config["split"] == "dev" else None,
        "cost_and_usage": journal.spend(),
        "evaluator_version": EVALUATOR_VERSION,
        "operational_failure_counts": dict(Counter(f["failure"] for f in failures if f["kind"] == "attempt")),
        "stop_reason": stop_reason,
    }
    manifest = {
        "run_id": config["run_id"], "as_of": now(), "latest_invocation": invocation,
        "invocations": journal.get("invocations"), "api_requests": requests,
        "case_attempts": [{**a, "result": None if a["result"] is None else {
            k: a["result"][k] for k in ("error", "detail", "latency_ms", "replayed_response")
        }} for a in attempts],
        "observed_model": journal.get("observed_model"), "invalidated": journal.get("invalidated"),
        "stop_reason": stop_reason,
    }
    write_rows(output, "predictions.jsonl", predictions)
    write_rows(output, "per_case_metrics.jsonl", scores)
    write_rows(output, "failure_cases.jsonl", failures)
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=[
        "method", "scope", "metric", "value", "n", "planned", "scored", "execution_failures",
    ])
    writer.writeheader()
    writer.writerows(csv_rows)
    write(output, "summary.csv", buffer.getvalue())
    write_json(output, "execution_manifest.json", manifest)
    write_json(output, "summary.json", summary)
    return summary
