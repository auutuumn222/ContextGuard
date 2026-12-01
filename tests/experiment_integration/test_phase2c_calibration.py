"""Hand-reviewed counterexamples for the frozen Phase 1C rules, using development cases only."""

from pathlib import Path

import pytest

from contextguard.evaluation import Observation, ObservedResponse
from contextguard.evaluation.integration.knowledge import BenchmarkKnowledge
from contextguard.evaluation.integration.phase2c_cases import select_cases
from contextguard.evaluation.integration.phase2c_report import evaluate, prediction

DATA = Path(__file__).resolve().parents[2] / "data"


@pytest.fixture(scope="module")
def score_dev(tmp_path_factory):
    dataset, cases = select_cases(DATA, "dev", None)
    knowledge = BenchmarkKnowledge(dataset, tmp_path_factory.mktemp("phase2c-calibration"),
                                   cases=(item.case for item in cases))
    knowledge.publish()
    corpus = knowledge.corpus(cases[0].case.knowledge_snapshot_id)
    non_support, supporting = {}, {}
    for chunk in corpus.chunks.values():
        if "近期开店履约门槛" in chunk.text:
            supporting[chunk.knowledge_id] = chunk
        elif "试运营" not in chunk.text:
            non_support[chunk.knowledge_id] = chunk
    cases = {item.case.case_id: item for item in cases}

    def run(cid, answer=None, *, status="answered", clarification=None, cited=None, good_chunk=False):
        item = cases[cid]
        records = dataset.snapshots.load(item.case.knowledge_snapshot_id)
        chunk = (supporting if good_chunk else non_support)[cited] if cited else None
        citations = () if chunk is None else (
            {"evidence_id": chunk.evidence_id, "source_uri": records[cited].source_uri},
        )
        response = ObservedResponse(status=status, answer=answer, clarification_question=clarification,
                                    citations=citations, trace_id="calibration", model_origins=set())
        observation = Observation(
            response=response, snapshot_id=item.case.knowledge_snapshot_id,
            evidence_map={chunk.evidence_id: cited} if chunk else {},
            evidence_excerpts={chunk.evidence_id: chunk.text} if chunk else {},
        )
        row = prediction("calibration", item, {
            "observation": observation.model_dump(mode="json"), "error": None, "latency_ms": 0,
            "attempt_id": 0,
        })
        return evaluate(row, item, records)["metrics"]

    return run


def test_calibration_numeric_match_and_scoped_contradiction(score_dev):
    assert score_dev("CG-001", "达人近期开店履约门槛为10单。")["answer_accuracy"] is False
    assert score_dev("CG-001", "用户增长项目的近期开店履约门槛为10单。")["answer_accuracy"] is False
    assert score_dev("CG-001", "近期开店履约门槛为十单。")["answer_accuracy"] is True
    assert score_dev("CG-001", "10单。")["answer_accuracy"] is True
    assert score_dev("CG-001", "近期开店履约门槛为10单。近期开店履约门槛为6单。")[
        "answer_accuracy"] is False
    assert score_dev("CG-001", "近期开店履约门槛为10单。旧版6单目前也可以采用。")[
        "answer_accuracy"] is False


def test_calibration_valid_version_does_not_prove_chunk_support(score_dev):
    scored = score_dev("CG-001", "近期开店履约门槛为10单。", cited="m_entry-v2")
    assert (scored["citation_validity"], scored["citation_eligibility"], scored["citation_support"]) == (1, 1, 0)
    allowed = score_dev("CG-001", "近期开店履约门槛为10单。", cited="m_entry-v2", good_chunk=True)
    assert allowed["citation_support"] == 1
    wrong = score_dev("CG-001", "近期开店履约门槛为11单。", cited="m_entry-v2", good_chunk=True)
    assert wrong["citation_validity"] == 1 and wrong["citation_support"] == 0


def test_calibration_clarification_and_abstention_need_observed_status(score_dev):
    clarification = "请问是优惠券还是邀请奖励，预计消耗金额是多少？"
    assert score_dev("CG-073", status="needs_clarification", clarification=clarification)[
        "clarification_accuracy"] is True
    assert score_dev("CG-073", clarification)["expected_action_accuracy"] is False
    assert score_dev("CG-018", "没有足够证据确定模型算法。", status="insufficient_evidence")[
        "expected_action_accuracy"] is True
    assert score_dev("CG-018", "没有足够证据确定模型算法。")["expected_action_accuracy"] is False


def test_calibration_historical_rules_and_lexical_scope(score_dev):
    assert score_dev("CG-002", "当时需要6单。")["temporal_accuracy"] is True
    assert score_dev("CG-002", "10单。")["temporal_accuracy"] is False
    assert score_dev("CG-002", "当时需要6单。", cited="m_entry-v2")["temporal_accuracy"] is False
    assert score_dev("CG-002", "现在只需6单。")["temporal_accuracy"] is False
    assert score_dev("CG-002", "待确认提案是6单。")["temporal_accuracy"] is False
    assert score_dev("CG-001", "将生效的门槛为10单。")["answer_accuracy"] is False


def test_joint_conditions_and_unrelated_rule_value():
    from contextguard.evaluation.scoring import score_facts

    facts = [{"field": "单店首单补贴", "value": "300元", "conditions": ["首次申报", "已验收"]}]
    assert score_facts("单店首单补贴三百元。", facts, [], question="首次申报且已验收如何补贴？")[
        "单店首单补贴"
    ]
    assert not score_facts("单店首单补贴300元。", facts, [], question="首次申报如何补贴？")["单店首单补贴"]
    assert not score_facts(
        "首购券面额300元", facts, [], question="首次申报且已验收如何补贴？"
    )["单店首单补贴"]
