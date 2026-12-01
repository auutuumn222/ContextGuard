import pytest
from pydantic import ValidationError

from contextguard.contracts import PreparedSnapshot, PublicationRecord


def test_publish_requires_index_review_and_passed_regression():
    candidate = PreparedSnapshot(
        snapshot_id="new", previous_snapshot_id="old", corpus_fingerprint="corpus",
        dense_index_version="dense", sparse_index_version="sparse", embedding_fingerprint="model",
    )
    payload = dict(
        change_id="change", feedback_id="feedback", base_snapshot_id="old",
        proposed_knowledge_ids=("version",), status="published", audit_event_id="event",
        reviewer_id="reviewer", candidate=candidate, regression_report_id="report",
    )
    with pytest.raises(ValidationError, match="passing regression"):
        PublicationRecord(**payload, regression_passed=False)
    assert PublicationRecord(**payload, regression_passed=True).candidate.snapshot_id == "new"
