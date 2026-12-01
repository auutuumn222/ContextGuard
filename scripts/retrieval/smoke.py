"""Run a real CPU embedding and local retrieval smoke test on fictional rules."""

import argparse
import json
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from contextguard.contracts import (
    BackendError, KnowledgeRecord, ModelOrigin, RecordNotFound, RetrievalRequest, UserContext,
)
from contextguard.retrieval import (
    BGEEmbeddingProvider, BM25Index, DenseIndex, MetadataAwareRetriever,
    RepositoryPermissionPolicy, SnapshotCorpus, Strategy,
)

SNAPSHOT = "smoke-fictional-v1"
AS_OF = datetime(2026, 12, 1, tzinfo=UTC)


class FixtureRepository:
    def __init__(self) -> None:
        fixtures = (
            ("travel", "demo", "出差结束后应在五个工作日内提交交通费和住宿费报销单。", ("staff",)),
            ("office", "demo", "使用共享会议室前，须在会议室管理系统提前预约。", ("staff",)),
            ("global", None, "办公用品应登记归还。", ("staff",)),
            ("restricted", "demo", "差旅费用报销时限为九个工作日。", ("finance",)),
        )
        self._records = tuple(
            KnowledgeRecord(
                knowledge_id=key, document_id=key, project_id=project,
                scope="project" if project else "global", title=key, topic="fictional",
                content=content, version="1", status="active", allowed_roles=roles,
                source_type="fictional", source_uri=f"fixture://{key}", authority_level=1,
                effective_from=AS_OF, created_at=AS_OF, updated_at=AS_OF,
            )
            for key, project, content, roles in fixtures
        )

    def list_records(self, *, snapshot_id):
        if snapshot_id != SNAPSHOT:
            raise RecordNotFound("Unknown smoke snapshot")
        return self._records

    def get(self, knowledge_id, *, snapshot_id):
        for record in self.list_records(snapshot_id=snapshot_id):
            if record.knowledge_id == knowledge_id:
                return record
        raise RecordNotFound("Unknown smoke record")

    def apply(self, *, operation_id, records):
        raise NotImplementedError("Read-only smoke snapshot")


def smoke(provider: BGEEmbeddingProvider) -> dict:
    repository = FixtureRepository()
    corpus = SnapshotCorpus(repository, SNAPSHOT)
    identity = UserContext(
        user_id="fixture-user", role="staff", allowed_projects={"demo"},
        current_project="demo", session_id="smoke",
    )
    grant = RepositoryPermissionPolicy(repository).authorize(
        RetrievalRequest(
            query="出差回单位多久必须申请报销？", project_ids={"demo"},
            user_context=identity, as_of=AS_OF, top_k=2,
        ),
        request_id="bge-smoke", snapshot_id=SNAPSHOT,
    )
    sparse = BM25Index(corpus)
    with TemporaryDirectory(prefix="contextguard-bge-smoke-") as directory:
        with DenseIndex(directory, provider) as dense:
            info = dense.build(corpus)
        with DenseIndex(directory, provider) as dense:
            assert dense.info(SNAPSHOT, content_id=corpus.content_id) == info
            by_strategy = {}
            for strategy in Strategy:
                retriever = MetadataAwareRetriever(corpus, dense=dense, sparse=sparse, strategy=strategy)
                result, run = retriever.retrieve_with_run(grant)
                ids = [item.knowledge_id for item in result.evidence]
                assert ids and ids[0] == "travel", (strategy, ids)
                assert all(rank.ranking.knowledge_id != "restricted" for rank in run.candidates)
                by_strategy[strategy] = {
                    "candidates": [asdict(rank) for rank in run.candidates],
                    "result_knowledge_ids": ids,
                    "index_version": run.index_version,
                    "duration_ms": round(run.duration_ms, 2),
                    "excluded_summary": run.excluded_summary.model_dump(mode="json"),
                }
    return {
        "outcome": "passed", "embedding_origin": ModelOrigin.LIVE.value,
        "model": provider.model_name, "revision": provider.revision,
        "dimension": provider.dimension, "as_of": AS_OF.isoformat(), "snapshot": SNAPSHOT,
        "query": grant.query, "strategies": by_strategy,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="Write the fictional smoke report to this path")
    args = parser.parse_args()
    try:
        report = smoke(BGEEmbeddingProvider())
    except (AssertionError, BackendError) as exc:
        report = {"outcome": "failed", "stage": "real_embedding_smoke", "reason": str(exc)}
    serialized = json.dumps(report, ensure_ascii=False, indent=2)
    print(serialized)
    if args.output is not None:
        args.output.write_text(serialized + "\n", encoding="utf-8")
    return 0 if report["outcome"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
