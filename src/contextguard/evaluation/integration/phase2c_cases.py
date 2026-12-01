"""Select development and independently authored conflict smoke cases."""

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from contextguard.contracts import BenchmarkCase, QueryRequest, UserContext
from contextguard.evaluation import Dataset

PILOT_IDS = ("CG-001", "CG-010", "CG-002", "CG-073", "CG-018", "CG-089")
CONFLICT_ID = "SMOKE-CONFLICT-01"


@dataclass(frozen=True)
class ExperimentCase:
    case: BenchmarkCase
    rubric: dict
    split: str

    def request(self) -> QueryRequest:
        return QueryRequest(
            query_id=self.case.case_id, query=self.case.question, user_context=self.case.user_context,
            as_of=self.case.as_of, conversation_history=self.rubric["history"],
        )


def development_cases(dataset: Dataset) -> list[ExperimentCase]:
    return [ExperimentCase(case, dataset.rubrics[case.case_id], "dev") for case in dataset.load("dev")]


def conflict_case(dataset: Dataset, snapshot_id: str) -> ExperimentCase:
    records = dataset.snapshots.load(snapshot_id)
    ids = frozenset({"c_entry-v1", "c_entry-parallel"})
    at = datetime.fromisoformat("2026-07-15T09:00:00+08:00")
    user = UserContext(
        user_id="synthetic-conflict-operator", role="operator", current_project="creator_marketing",
        allowed_projects={"creator_marketing"}, session_id=CONFLICT_ID,
    )
    from contextguard.evaluation.dataset import accessible, in_interval

    if not all(records[key].status == "active" and accessible(records[key], user)
               and in_interval(records[key], at) for key in ids):
        raise ValueError("the conflict smoke requires two authorized active rules")
    return ExperimentCase(BenchmarkCase(
        case_id=CONFLICT_ID, question="我在给常规达人合作号建单，两份正式清单的近月有效内容门槛不同。请核对各自口径，我现在能按哪条放行？",
        category="conflict", user_context=user, as_of=at, knowledge_snapshot_id=snapshot_id,
        expected_project_ids={"creator_marketing"}, expected_status="needs_confirmation",
        expected_evidence_ids=ids, tags={"conflict"},
    ), {
        "history": [], "required_facts": [], "alternatives": [], "clarification_terms": [],
        "required_retrieval_steps": 0, "judge_mode": "rules",
    }, "smoke")


def select_cases(root: Path, split: str, snapshot_id: str | None) -> tuple[Dataset, list[ExperimentCase]]:
    dataset = Dataset(root)
    if split == "smoke":
        return dataset, [conflict_case(dataset, snapshot_id or dataset.snapshots.snapshot_ids[0])]
    cases = development_cases(dataset)
    if snapshot_id is not None and any(item.case.knowledge_snapshot_id != snapshot_id for item in cases):
        raise ValueError("the requested snapshot must match the fixed development cases")
    return dataset, cases
