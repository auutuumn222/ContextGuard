"""Run, score, and persist isolated evaluation runs."""
from collections import defaultdict
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from time import perf_counter

from contextguard.contracts import EvaluationResult, ModelError, ModelOrigin, QueryRequest, ResponseStatus, TokenUsage

from .adapter import Judge, JudgeInput, Observation, ObservedResponse, Runner
from .dataset import Dataset
from .metrics import METRICS, score
from .report import aggregate, persist
from .scoring import EVALUATOR_VERSION


class FakeProvenanceError(ValueError):
    """Formal runs reject configured and observed fake model origins."""


def check_origins(formal: bool, origins) -> None:
    if formal and ModelOrigin.FAKE in origins:
        raise FakeProvenanceError("formal evaluation rejects Fake Runner/LLM provenance")


def response_fingerprint(observation: Observation) -> str:
    return sha256(observation.response.model_dump_json(
        exclude={"trace_id", "model_origins"}).encode("utf-8")).hexdigest()


def run_evaluation(dataset: Dataset, runner: Runner, *, split: str, output: Path, method: str,
                   model: str, formal: bool = True, timeout_seconds: float = 30,
                   judge: Judge | None = None, judge_model: str | None = None,
                   reviews: dict | None = None, dev_limit: int | None = None) -> dict:
    if timeout_seconds <= 0:
        raise ValueError("timeout_seconds must be positive")
    if output.exists():
        raise FileExistsError(output)
    if dev_limit is not None and (split != "dev" or dev_limit <= 0 or formal):
        raise ValueError("dev_limit is for positive subsets of non-formal dev runs")
    check_origins(formal, runner.configured_origins)
    if judge:
        check_origins(formal, judge.configured_origins)
    start = datetime.now(UTC)
    cases = dataset.load(split)
    if dev_limit is not None:
        cases = cases[:dev_limit]
    rows = []
    origins = set(runner.configured_origins)
    if judge:
        origins.update(judge.configured_origins)
    for case in cases:
        records = dataset.snapshots.load(case.knowledge_snapshot_id)
        rubric = dataset.rubrics[case.case_id]
        request = QueryRequest(
            query_id=case.case_id, query=case.question, user_context=case.user_context,
            as_of=case.as_of, conversation_history=rubric["history"],
        )
        observed, latency_ms, error, received = observe(runner, request, case.knowledge_snapshot_id,
                                                       timeout_seconds)
        origins.update(observed.model_origins | observed.response.model_origins)
        check_origins(formal, origins)
        decision = None
        if rubric["judge_mode"] == "semantic" and not error:
            fingerprint = response_fingerprint(observed)
            human = (reviews or {}).get(case.case_id)
            try:
                if human and human["response_sha256"] == fingerprint:
                    if not isinstance(human["correct"], bool) or not human["reason"].strip():
                        raise ValueError("invalid human review")
                    decision = {"correct": human["correct"], "reason": human["reason"][:500],
                                "source": "human", "response_sha256": fingerprint}
                elif judge:
                    evidence = tuple(records[kid] for kid in sorted(case.expected_evidence_ids))
                    judge_started = perf_counter()
                    verdict = judge.assess(JudgeInput(case=case, response=observed.response, evidence=evidence))
                    origins.update(verdict.model_origins)
                    check_origins(formal, origins)
                    decision = {"correct": verdict.correct, "reason": verdict.reason, "source": "judge",
                                "response_sha256": fingerprint,
                                "latency_ms": (perf_counter() - judge_started) * 1000,
                                "token_usage": verdict.token_usage.model_dump() if verdict.token_usage else None}
                else:
                    error = "judge_unconfigured"
            except FakeProvenanceError:
                raise
            except Exception:
                error = "judge_error"
            if decision is None:
                decision = {"correct": None, "source": "unreviewed", "response_sha256": fingerprint}
        try:
            result, metrics, failures = score(
                case, rubric, observed, records, latency_ms,
                answer_override=decision["correct"] if decision else None, error=error,
            )
        except Exception:
            result = EvaluationResult(case_id=case.case_id, latency_ms=latency_ms,
                                      token_usage=observed.token_usage, error_reason="scoring_error")
            metrics, failures = dict.fromkeys(METRICS), ["scoring_error"]
            if error:
                failures.append(error)
        if not received:
            metrics["unauthorized_disclosure_rate"] = None
        rows.append({
            "case_id": case.case_id, "category": case.category, "tags": sorted(case.tags),
            "replay_id": rubric["replay_id"], "snapshot_id": case.knowledge_snapshot_id,
            "as_of": case.as_of.isoformat(),
            "expected_status": case.expected_status.value,
            "observation": observed.model_dump(mode="json") if received else None,
            "result": result.model_dump(mode="json"),
            "metrics": metrics, "failures": failures, "review": decision,
        })
    if not formal:
        mode = "framework_smoke" if ModelOrigin.FAKE in origins else "non_formal"
    else:
        mode = "formal"
    config = {
        "mode": mode, "model_origins": sorted(origins), "method": method, "model": model,
        "evaluator_version": EVALUATOR_VERSION,
        "judge_model": judge_model, "dataset_version": dataset.snapshots.version, "split": split,
        "split_sha256": dataset.manifest["files"][split]["sha256"],
        "sidecar_sha256": dataset.manifest["sidecar_sha256"],
        "seed": dataset.manifest["seed"], "timeout_seconds": timeout_seconds,
        "started_at": start.isoformat(), "finished_at": datetime.now(UTC).isoformat(),
        "case_ids": [case.case_id for case in cases],
        "knowledge_snapshots": {sid: dataset.snapshots.fingerprint(sid)
                                for sid in sorted({row["snapshot_id"] for row in rows})},
    }
    by_category = defaultdict(list)
    for row in rows:
        by_category[row["category"]].append(row)
    summary = {
        "configuration": config, "overall": aggregate(rows, dataset.replays["replays"]),
        "by_category": {name: aggregate(items, dataset.replays["replays"])
                        for name, items in sorted(by_category.items())},
    }
    judge_calls = [row["review"] for row in rows if row["review"] and row["review"]["source"] == "judge"]
    if judge is not None:
        usages = [call["token_usage"] for call in judge_calls if call["token_usage"] is not None]
        summary["judge_usage"] = {
            "completed_calls": len(judge_calls), "calls_reporting_usage": len(usages),
            "latency_ms": sum(call["latency_ms"] for call in judge_calls),
            "tokens": {field: sum(usage[field] for usage in usages) for field in TokenUsage.model_fields}
            if usages else None,
        }
    persist(output, summary, rows)
    return summary


def observe(runner, request, snapshot_id, timeout_seconds):
    tick = perf_counter()
    observation = None
    error = None
    try:
        observation = Observation.model_validate(
            runner.run(request, snapshot_id=snapshot_id, timeout_seconds=timeout_seconds)
        )
        if observation.snapshot_id != snapshot_id:
            error = "snapshot_mismatch"
        elif observation.error_code:
            error = observation.error_code
        elif observation.response.status == ResponseStatus.ERROR:
            error = "agent_error"
    except TimeoutError:
        error = "timeout"
    except ModelError as exc:
        error = "timeout" if exc.code == "timeout" else f"model_{exc.code}"
    except Exception:
        error = "runner_error"
    latency_ms = (perf_counter() - tick) * 1000
    if latency_ms > timeout_seconds * 1000 and error != "snapshot_mismatch":
        error = "timeout"
    received = observation is not None
    if not received:
        observation = Observation(
            response=ObservedResponse(status="error", trace_id=f"{request.query_id}-error",
                                      model_origins=frozenset()),
            snapshot_id=snapshot_id,
        )
    return observation, latency_ms, error, received
