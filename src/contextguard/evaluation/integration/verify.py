"""Acceptance checks over the unchanged synthetic dataset and real indexes."""

from contextlib import ExitStack

from contextguard.contracts import AccessDenied, BackendError, EvidenceEligibility, RetrievalRequest
from contextguard.retrieval import BM25Index, DenseIndex, MetadataAwareRetriever, Strategy

from .knowledge import BenchmarkKnowledge


def check(condition: object, message: str) -> None:
    if not condition:
        raise BackendError(message)


def verify_retrieval(knowledge: BenchmarkKnowledge, embedding) -> dict:
    dataset = knowledge.dataset
    cases = [case for split in dataset.manifest["files"] for case in dataset.load(split)]
    for case in cases:
        ids = case.expected_evidence_ids | case.forbidden_evidence_ids
        check(ids <= knowledge.expected[case.knowledge_snapshot_id].keys(), "unknown benchmark evidence ID")

    update_cases = {case.case_id: case for case in dataset.load("update")}
    release = next(pair for pair in dataset.replays["replays"] if pair["expect_change"])
    probes = [update_cases[release[key]] for key in ("before_case_id", "after_case_id")]
    dev = dataset.load("dev")
    historic = next(case for case in dev if "historical" in case.tags)
    role = next(case for case in dev if "role_acl" in case.tags and case.forbidden_evidence_ids)
    checks = []
    with ExitStack() as resources:
        snapshots = {}
        for snapshot_id in knowledge.expected:
            corpus = knowledge.corpus(snapshot_id)
            dense = resources.enter_context(DenseIndex(knowledge.index_path(snapshot_id), embedding))
            dense.info(snapshot_id, content_id=corpus.content_id)
            sparse = BM25Index(corpus)
            sparse.version(snapshot_id, content_id=corpus.content_id)
            snapshots[snapshot_id] = (corpus, dense, sparse)

        for case in (*probes, historic, role):
            snapshot_id = case.knowledge_snapshot_id
            corpus, dense, sparse = snapshots[snapshot_id]
            user = case.user_context
            projects = frozenset({user.current_project} if user.current_project else ())
            history = case is historic
            proposal = RetrievalRequest(
                query=case.question, project_ids=projects, user_context=user,
                as_of=case.as_of, top_k=40, include_history=history,
            )
            grant = knowledge.policy.authorize(proposal, request_id=case.case_id, snapshot_id=snapshot_id)
            authorized = {
                chunk.chunk_id: (record, chunk, eligibility)
                for record, chunk, eligibility in knowledge.repository.authorized_chunks(grant)
            }
            for strategy in Strategy:
                retriever = MetadataAwareRetriever(corpus, dense=dense, sparse=sparse, strategy=strategy)
                result, run = retriever.retrieve_with_run(grant)
                check(result.retrieval_metadata.knowledge_snapshot_id == snapshot_id, "wrong index snapshot")
                for evidence in result.evidence:
                    record, chunk, eligibility = authorized[evidence.chunk_id]
                    check(
                        (evidence.knowledge_id, evidence.source_uri, evidence.content, evidence.eligibility)
                        == (record.knowledge_id, record.source_uri, chunk.content, eligibility),
                        "retrieved evidence differs from authorized SQLite chunk",
                    )
                authorized_ids = {corpus.chunks[key].evidence_id for key in authorized}
                check(all(item.evidence_id in authorized_ids for item in run.candidates), "unauthorized candidate")
                check(run.index_version, "query did not exercise the selected index")
                found = {item.knowledge_id for item in result.evidence}
                if case is role:
                    check(not found & case.forbidden_evidence_ids, "restricted evidence reached results")
                    check(not grant.candidate_knowledge_ids & case.forbidden_evidence_ids, "restricted grant")
                elif strategy == Strategy.HYBRID:
                    check(case.expected_evidence_ids <= found, "hybrid missed expected probe evidence")
                    if history:
                        historical = {
                            item.knowledge_id for item in result.evidence
                            if item.eligibility == EvidenceEligibility.HISTORICAL_RULE
                        }
                        check(case.expected_evidence_ids <= historical, "wrong historical qualification")
                checks.append({
                    "case_id": case.case_id, "strategy": strategy.value, "snapshot_id": snapshot_id,
                    "count": len(result.evidence), "index_version": run.index_version,
                    "dense_version": run.dense_index_version, "sparse_version": run.sparse_index_version,
                    "matched_expected": len(found & case.expected_evidence_ids),
                })

        outsiders = knowledge.policy.rules.projects - role.user_context.allowed_projects
        check(outsiders, "expected a project outside the operator's scope")
        try:
            knowledge.policy.authorize(
                RetrievalRequest(
                    query=role.question, project_ids=outsiders, user_context=role.user_context,
                    as_of=role.as_of, top_k=1,
                ), request_id=role.case_id, snapshot_id=role.knowledge_snapshot_id,
            )
        except AccessDenied:
            pass
        else:
            raise BackendError("cross-project grant was issued")
        before, after = probes
        try:
            snapshots[before.knowledge_snapshot_id][1].info(after.knowledge_snapshot_id)
        except BackendError:
            pass
        else:
            raise BackendError("Qdrant accepted a different snapshot")

    return {
        "validated_benchmark_cases": len(cases), "cross_project_denied": True,
        "index_snapshot_mismatch_rejected": True, "runs": checks,
    }
