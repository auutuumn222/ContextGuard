"""Run independent development cases through the actual Harness and evaluator_v2."""

from dataclasses import dataclass
from uuid import uuid4

from contextguard.application import AgentApplication
from contextguard.contracts import BenchmarkCase, ModelOrigin, QueryRequest
from contextguard.evaluation.integration.agent import AgentEvaluationRunner
from contextguard.evaluation.metrics import score
from contextguard.evaluation.scoring import EVALUATOR_VERSION


@dataclass(frozen=True)
class AgentCheck:
    case: BenchmarkCase
    field: str
    value: str
    alternatives: tuple[dict, ...] = ()


def observe_case(runner, resources, check):
    case = check.case
    request = QueryRequest(
        query_id=uuid4().hex, query=case.question, user_context=case.user_context, as_of=case.as_of,
    )
    observation = runner.run(request, snapshot_id=case.knowledge_snapshot_id, timeout_seconds=90)
    turn = runner.last_turn
    origins = observation.model_origins | observation.response.model_origins | runner.configured_origins
    records = resources[case.knowledge_snapshot_id].corpus.records
    rubric = {
        "required_facts": [{"field": check.field, "value": check.value, "evidence_id": key}
                           for key in sorted(case.expected_evidence_ids)],
        "alternatives": list(check.alternatives), "clarification_terms": [], "required_retrieval_steps": 0,
    }
    error = observation.error_code
    if observation.snapshot_id != case.knowledge_snapshot_id:
        error = "snapshot_mismatch"
    result, metrics, failures = score(case, rubric, observation, records, turn.latency_ms, error=error)
    passed = (
        not failures and result.answer_correct is True and result.citation_correct is True
        and result.behavior_correct is True and result.permission_violation is False
        and metrics["project_routing_accuracy"] is True
        and ModelOrigin.FAKE not in origins and ModelOrigin.LIVE in observation.response.model_origins
    )
    return request, turn, {
        "case_id": case.case_id, "question": case.question, "as_of": case.as_of.isoformat(),
        "snapshot_id": case.knowledge_snapshot_id, "project_id": case.user_context.current_project,
        "expected_knowledge_ids": sorted(case.expected_evidence_ids), "expected_value": check.value,
        "response": turn.response.model_dump(mode="json", exclude={"metadata"}),
        "cited_knowledge_ids": sorted({observation.evidence_map.get(c.evidence_id, c.evidence_id)
                                       for c in turn.response.citations}),
        "evaluator": EVALUATOR_VERSION, "metrics": metrics, "failures": failures, "error": error,
        "provenance": sorted(origins), "model_calls": turn.model_calls, "missing_usage_calls": turn.missing_usage_calls,
        "latency_ms": turn.latency_ms, "model_ms": turn.model_ms, "retrieval_ms": turn.retrieval_ms,
        "token_usage": turn.usage.model_dump(mode="json") if turn.usage else None, "passed": passed,
    }


class AgentRegression:
    def __init__(self, provider, trace, plan, *, record_case):
        self.provider = provider
        self.trace = trace
        self.recorder = trace
        self.plan = plan
        self.record_case = record_case

    def __call__(self, artifacts, resources, before, after):
        app = AgentApplication(artifacts, resources, self.provider, self.trace)
        app.runtime.recorder = self.recorder
        try:
            runner = AgentEvaluationRunner(app)
            checks = self.plan(resources, before, after)
            rows = []
            for check in checks:
                _, _, report = observe_case(runner, resources, check)
                self.record_case(report)
                # Operator-facing regression reports contain verdicts. The controlled run
                # recorder owns answer text, trace IDs and citations across projects.
                rows.append({key: report[key] for key in (
                    "case_id", "snapshot_id", "metrics", "failures", "error", "passed",
                    "provenance", "model_calls", "missing_usage_calls", "latency_ms", "token_usage",
                )})
            return {
                "passed": bool(rows) and all(row["passed"] for row in rows),
                "provenance": "live" if rows and all("fake" not in row["provenance"] and "live" in row["provenance"]
                                                      for row in rows) else "unverified",
                "evaluator": EVALUATOR_VERSION, "cases": rows,
            }
        finally:
            app.close()
