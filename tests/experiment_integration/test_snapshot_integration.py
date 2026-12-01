from pathlib import Path
from uuid import uuid4

import pytest

from contextguard.contracts import WriteConflict
from contextguard.evaluation import Dataset
from contextguard.evaluation.integration.knowledge import BenchmarkKnowledge

DATA = Path(__file__).resolve().parents[2] / "data"


def test_named_snapshots_round_trip_and_canonical_chunks(tmp_path):
    knowledge = BenchmarkKnowledge(Dataset(DATA), tmp_path)
    knowledge.publish()
    assert knowledge.repository.list_snapshots()[1:] == tuple(knowledge.expected)
    reopened = BenchmarkKnowledge(Dataset(DATA), tmp_path)
    reopened.publish()
    for name, records in reopened.expected.items():
        corpus = reopened.corpus(name)
        assert corpus.records == records
        for item in corpus.chunks.values():
            chunks = reopened.repository.list_chunks(item.knowledge_id, snapshot_id=name)
            assert any((item.chunk_id, item.text) == (part.chunk_id, part.content) for part in chunks)


def test_explicit_snapshot_id_is_replayable_and_reuse_conflicts(tmp_path):
    knowledge = BenchmarkKnowledge(Dataset(DATA), tmp_path)
    repo = knowledge.repository
    initial = repo.latest_snapshot_id()
    name = "explicit"
    args = {"operation_id": uuid4().hex, "records": (), "expected_snapshot_id": initial,
            "publish_snapshot_id": name}
    assert repo.apply(**args).snapshot_id == name
    assert repo.apply(**args).snapshot_id == name
    with pytest.raises(WriteConflict, match="already exists"):
        repo.apply(operation_id="another", records=(), expected_snapshot_id=name, publish_snapshot_id=name)
    with pytest.raises(WriteConflict, match="changed"):
        repo.apply(operation_id="stale", records=(), expected_snapshot_id=initial, publish_snapshot_id="new")
