"""Publish verified benchmark snapshots into an isolated SQLite repository."""

from collections.abc import Iterable, Mapping
from pathlib import Path

from contextguard.contracts import BackendError, BenchmarkCase, IngestionRequest, KnowledgeRecord, UserContext
from contextguard.evaluation import Dataset
from contextguard.knowledge import (
    DocumentIngestionService, KnowledgeAccessRules, KnowledgePermissionPolicy,
    SQLiteKnowledgeRepository,
)
from contextguard.retrieval import SnapshotCorpus


class BenchmarkKnowledge:
    def __init__(self, dataset: Dataset, workdir: Path, *,
                 cases: Iterable[BenchmarkCase] | None = None) -> None:
        workspace = workdir.resolve()
        if workspace.is_relative_to(dataset.root.resolve()):
            raise ValueError("runtime workspace must be outside the fixed dataset tree")
        if cases is None:
            validated = dataset.validate()
            cases = (case for split in validated["cases"] for case in dataset.load(split))
        self.dataset = dataset
        self.workdir = workspace
        self.expected = {key: dataset.snapshots.load(key) for key in dataset.snapshots.snapshot_ids}
        records = [record for rows in self.expected.values() for record in rows.values()]
        projects = frozenset(record.project_id for record in records if record.project_id)
        publisher = "synthetic_dataset_publisher"
        roles = frozenset(role for record in records for role in record.allowed_roles)
        roles |= frozenset(case.user_context.role for case in cases)
        rules = KnowledgeAccessRules(
            projects=projects, roles=roles | {publisher},
            project_publishers={publisher}, global_publishers={publisher},
        )
        workspace.mkdir(parents=True, exist_ok=True)
        self.repository = SQLiteKnowledgeRepository(workspace / "knowledge.sqlite", project_ids=projects)
        self.policy = KnowledgePermissionPolicy(self.repository, rules=rules)
        self._service = DocumentIngestionService(self.repository, rules=rules)
        self._actor = UserContext(
            user_id=publisher, role=publisher, allowed_projects=projects, session_id="synthetic-import",
        )

    def publish(self) -> None:
        initial, *published = self.repository.list_snapshots()
        if tuple(published) != tuple(self.expected)[:len(published)]:
            raise BackendError("SQLite workspace contains a different snapshot history")
        previous: Mapping[str, KnowledgeRecord] = {}
        parent = initial
        for name, expected in self.expected.items():
            if name not in published:
                if previous.keys() - expected.keys():
                    raise BackendError("Dataset snapshot removes a published knowledge version")
                changes = tuple(
                    record for key, record in expected.items() if previous.get(key) != record
                )
                self._service.ingest(
                    IngestionRequest(
                        operation_id=f"dataset:{name}:{self.dataset.snapshots.fingerprint(name)}",
                        records=changes, user_context=self._actor,
                    ),
                    expected_snapshot_id=parent, publish_snapshot_id=name,
                )
            self.verify(name)
            previous, parent = expected, name

    def verify(self, snapshot_id: str) -> None:
        rows = self.repository.list_records(snapshot_id=snapshot_id)
        if {record.knowledge_id: record for record in rows} != self.expected[snapshot_id]:
            raise BackendError("SQLite snapshot differs from the verified dataset")

    def corpus(self, snapshot_id: str) -> SnapshotCorpus:
        self.verify(snapshot_id)
        return SnapshotCorpus(self.repository, snapshot_id, chunk_repository=self.repository)

    def index_path(self, snapshot_id: str) -> Path:
        # The dataset ID is also the repository ID. Hash the directory component for Windows.
        return self.workdir / "qdrant" / self.dataset.snapshots.fingerprint(snapshot_id)
