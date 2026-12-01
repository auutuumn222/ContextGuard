"""Project an actual Harness turn into the shared evaluation protocol."""

from contextguard.application import AgentApplication
from contextguard.contracts import ModelOrigin, QueryRequest, TraceEventType
from contextguard.evaluation import Observation, ObservedResponse


class AgentEvaluationRunner:
    def __init__(self, app: AgentApplication) -> None:
        self.app = app
        self.last_turn = None

    @property
    def configured_origins(self) -> frozenset[ModelOrigin]:
        return frozenset({self.app.provider.origin, *(
            item.dense.embedding_origin for item in self.app.snapshots.values()
        )})

    def run(self, request: QueryRequest, *, snapshot_id: str, timeout_seconds: float) -> Observation:
        result = self.app.run(request, snapshot_id, seed_history=True)
        self.last_turn = result
        steps = tuple(
            event.output_summary.evidence_ids for event in result.trace
            if event.event_type == TraceEventType.RETRIEVAL and event.metadata.error_code is None
        )
        seen = {key for step in steps for key in step}
        corpus = self.app.snapshots[snapshot_id].corpus
        recorded_contexts = {
            key for event in result.trace if event.step_id.endswith(":context_budget")
            for key in event.output_summary.evidence_ids
        }
        evidence = {chunk.evidence_id: chunk for chunk in corpus.chunks.values() if chunk.evidence_id in seen}
        resolved = result.response.metadata.get("resolved_project_ids")
        reason = result.response.metadata.get("reason")
        error_code = None
        if result.response.status == "error":
            error_code = "timeout" if reason in {"tool_timeout", "session_timeout"} else (
                "model_error" if reason in {"model_failure", "request_budget_exhausted"} else "backend_error"
            )
        return Observation(
            response=ObservedResponse.from_agent(result.response), snapshot_id=snapshot_id,
            resolved_project_ids=None if resolved is None else frozenset(resolved),
            retrieval_steps=steps,
            evidence_map={key: item.knowledge_id for key, item in evidence.items()},
            evidence_excerpts={key: item.text for key, item in evidence.items() if key in recorded_contexts},
            token_usage=result.usage, model_origins=result.response.model_origins | (
                {self.app.snapshots[snapshot_id].dense.embedding_origin} if steps else set()
            ),
            error_code=error_code if result.latency_ms <= timeout_seconds * 1000 else "timeout",
        )
