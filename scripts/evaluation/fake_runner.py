"""Limited synthetic fixture runner for exercising the report pipeline."""

from contextguard.contracts import Citation, ModelOrigin, TokenUsage
from contextguard.evaluation import Observation, ObservedResponse, SnapshotStore

FAKE = frozenset({ModelOrigin.FAKE})


class FakeRunner:
    configured_origins = FAKE

    def __init__(self, snapshots: SnapshotStore, model: str):
        self.snapshots = snapshots

    def run(self, request, *, snapshot_id, timeout_seconds):
        selected = []
        answer = None
        # One intentionally narrow fixture exercises before/after snapshot changes.
        if request.query.startswith("首笔商家订单签收后符合要求"):
            selected = [record for record in self.snapshots.load(snapshot_id).values()
                        if record.topic == "m_subsidy" and record.status == "active"
                        and record.version != "companion"]
            section = selected[0].content.split("\n\n")[3]
            answer = section.split("。", 1)[0] + "。"
        ids = tuple(item.knowledge_id for item in selected)
        return Observation(
            response=ObservedResponse(
                answer=answer, status="answered" if answer else "insufficient_evidence",
                trace_id=f"fake-{request.query_id}", model_origins=FAKE,
                citations=tuple(Citation(evidence_id=item.knowledge_id, source_uri=item.source_uri)
                                for item in selected),
            ),
            snapshot_id=snapshot_id, retrieval_steps=(ids,) if ids else (),
            resolved_project_ids=tuple(filter(None, (request.user_context.current_project,))),
            token_usage=TokenUsage(prompt_tokens=0, completion_tokens=0, total_tokens=0),
        )
