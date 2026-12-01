import pytest
from pydantic import ValidationError

from contextguard.contracts import AnswerVerification, ContextPackage, Evidence, EvidenceAssessment


def test_pending_evidence_stays_in_its_own_bucket():
    pending = Evidence(
        evidence_id="e", knowledge_id="k", chunk_id="c", content="提案", project_id="p",
        version="v2", status="pending", source_uri="memory:proposal", retrieval_score=0.1,
        eligibility="pending_background",
    )
    fields = {"system_instructions": "以授权证据为准", "user_query": "现在的规则是什么？",
              "token_budget": {"max_input_tokens": 200, "estimated_input_tokens": 80}}
    assert ContextPackage(**fields, pending_evidence=(pending,)).pending_evidence == (pending,)
    with pytest.raises(ValidationError, match="eligibility bucket"):
        ContextPackage(**fields, active_evidence=(pending,))


def test_conflict_cannot_be_labeled_sufficient_or_verified():
    with pytest.raises(ValidationError, match="unresolved"):
        EvidenceAssessment(sufficient=True, eligible_evidence_ids={"e"},
                           conflicting_evidence_ids={"e2"}, recommended_action="generate_answer")
    with pytest.raises(ValidationError, match="eligible support"):
        AnswerVerification(status="verified", citations_valid=True, evidence_eligible=False)
