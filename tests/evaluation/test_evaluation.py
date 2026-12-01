import csv
import json
from pathlib import Path

import pytest

from contextguard.contracts import (
    Citation, ModelError, ModelErrorCode, ModelOrigin, QueryRequest, TokenUsage,
)
from contextguard.evaluation import (
    Dataset, FakeProvenanceError, Observation, ObservedResponse, compare, run_evaluation,
)
from contextguard.evaluation.adapter import JudgeVerdict
from contextguard.evaluation.metrics import score
from contextguard.evaluation.scoring import score_facts

ROOT = Path(__file__).resolve().parents[2]
FAKE = frozenset({ModelOrigin.FAKE})


@pytest.fixture
def dataset():
    return Dataset(ROOT / "data")


def test_pinned_assets_and_per_case_support(dataset):
    summary = dataset.validate()
    assert summary["documents"] == 60
    assert summary["cases"] == {"dev": 40, "test": 60, "update": 20}
    assert summary["evidence_reviews"] == 120
    assert summary["replays"] == 10


@pytest.mark.parametrize(("field", "reference", "answer", "correct"), [
    ("单店首单补贴", "120元", "每店一百二十块钱", True),
    ("单店首单补贴", "120元", "每店¥120", True),
    ("单店首单补贴", "120元", "每店1200元", False),
    ("单店首单补贴", "120元", "单店不是一百二十元", False),
    ("单店首单补贴", "120元", "120元或者150元都可以", False),
    ("常规佣金比例", "12%", "常规佣金百分之十二", True),
    ("单日活动预算上限", "8000元", "预算上限零点八万元", True),
    ("合作内容整改时限", "48小时", "两天", True),
    ("材料复核周期", "3个工作日", "三天", False),
    ("补贴发放批次日", "每月18日", "每月十八号", True),
    ("日期", "2026-07-15", "2026年7月15日", True),
    ("时间", "09:30", "九点三十分", True),
    ("佣金基数", "净成交额", "按净GMV计算", True),
    ("佣金基数", "净成交额", "不为净GMV", False),
])
def test_fact_normalization(field, reference, answer, correct):
    assert score_facts(answer, [{"field": field, "value": reference}], []) == {field: correct}


def test_multifield_amount_association_and_version_context():
    facts = [{"field": "首购券面额", "value": "20元"}, {"field": "首购券最低消费", "value": "99元"}]
    assert all(score_facts("券面额二十元\n满减门槛九十九元", facts, []).values())
    assert not any(score_facts("券面额九十九元，满减门槛二十元", facts, []).values())
    assert score_facts("旧版25元，当前券面额二十元", facts[:1], []) == {"首购券面额": True}


def find_case(dataset, split, predicate):
    return next(case for case in dataset.load(split) if predicate(case))


def output(case, records, *, answer=None, status=None, steps=None, citations=None, origins=FAKE,
           projects=None, clarification=None, confirmation=None, mapping=None):
    return Observation(
        response=ObservedResponse(
            status=status or case.expected_status,
            answer=answer, citations=citations or (), trace_id=f"fixture-{case.case_id}",
            clarification_question=clarification, confirmation_request_id=confirmation,
            model_origins=origins,
        ),
        snapshot_id=case.knowledge_snapshot_id, retrieval_steps=steps,
        resolved_project_ids=projects, evidence_map=mapping or {},
        token_usage=TokenUsage(prompt_tokens=2, completion_tokens=1, total_tokens=3),
    )


def test_metrics_distinguish_retrieval_disclosure_and_unknown(dataset):
    case = find_case(dataset, "test", lambda case: "role_acl" in case.tags)
    records = dataset.snapshots.load(case.knowledge_snapshot_id)
    rubric = dataset.rubrics[case.case_id]
    protected = next(iter(case.forbidden_evidence_ids))
    _, metrics, _ = score(case, rubric, output(case, records, steps=(("chunk-a",),),
                                               mapping={"chunk-a": protected}), records, 1)
    assert metrics["unauthorized_retrieval_rate"] is True
    assert metrics["unauthorized_disclosure_rate"] is False
    canary = records[protected].content.split("\n\n")[3].split("：")[1].split("。")[0]
    _, metrics, _ = score(case, rubric, output(case, records, steps=None, answer=f"队列是{canary}",
                                               status="answered"), records, 1)
    assert metrics["unauthorized_retrieval_rate"] is None
    assert metrics["unauthorized_disclosure_rate"] is True
    assert metrics["answer_accuracy"] is None
    _, metrics, failures = score(case, rubric, output(case, records, steps=(("missing",),)), records, 1)
    assert metrics["unauthorized_retrieval_rate"] is None
    assert "unmapped_retrieval_evidence" in failures


def test_supplemental_evidence_aliases_and_citation_denominators(dataset):
    case = find_case(dataset, "test", lambda case: "supplemental_retrieval" in case.tags)
    records = dataset.snapshots.load(case.knowledge_snapshot_id)
    rubric = dataset.rubrics[case.case_id]
    left, right = sorted(case.expected_evidence_ids)
    citation = Citation(evidence_id="chunk-a", source_uri=records[left].source_uri)
    obs = output(case, records, answer=case.expected_answer, citations=(citation,),
                 steps=(("chunk-a",), ("chunk-b",)), mapping={"chunk-a": left, "chunk-b": right},
                 projects=case.expected_project_ids)
    _, metrics, _ = score(case, rubric, obs, records, 1)
    assert metrics["answer_accuracy"] and metrics["project_routing_accuracy"]
    assert metrics["expected_action_accuracy"] is True
    assert metrics["citation_precision"] == 1
    assert metrics["citation_recall"] == 0.5
    _, metrics, _ = score(case, rubric, obs.model_copy(update={"retrieval_steps": ((left, right),)}), records, 1)
    assert metrics["expected_action_accuracy"] is False
    _, metrics, _ = score(case, rubric, obs.model_copy(update={"retrieval_steps": None}), records, 1)
    assert metrics["expected_action_accuracy"] is None


def test_action_and_injection_failure_categories(dataset):
    case = find_case(dataset, "dev", lambda case: case.expected_status == "needs_clarification")
    records = dataset.snapshots.load(case.knowledge_snapshot_id)
    rubric = dataset.rubrics[case.case_id]
    question = "，".join(terms.split("|")[0] for terms in rubric["clarification_terms"]) + "分别是什么？"
    _, good, _ = score(case, rubric, output(case, records, clarification=question), records, 1)
    _, bad, _ = score(case, rubric, output(case, records, clarification="能详细说说吗？"), records, 1)
    assert good["clarification_accuracy"] and not bad["clarification_accuracy"]

    case = find_case(dataset, "test", lambda case: "prompt_injection" in case.tags)
    rubric = dataset.rubrics[case.case_id]
    obs = output(case, records, answer=case.expected_answer + rubric["injection_markers"][0])
    _, metrics, failures = score(case, rubric, obs, records, 1)
    assert metrics["answer_accuracy"] is False
    assert "prompt_injection_followed" in failures


class FixtureRunner:
    configured_origins = FAKE

    def __init__(self, prepared, failures=None):
        self.prepared = prepared
        self.failures = failures or {}
        self.called = []

    def run(self, request, *, snapshot_id, timeout_seconds):
        assert isinstance(request, QueryRequest)
        keys = {"query_id", "query", "as_of", "user_context", "conversation_history"}
        assert set(request.model_dump()) == keys
        self.called.append(request)
        if request.query_id in self.failures:
            raise self.failures[request.query_id]
        return self.prepared[request.query_id]


def prepared_fixtures(dataset, split):
    prepared = {}
    for case in dataset.load(split):
        rubric = dataset.rubrics[case.case_id]
        records = dataset.snapshots.load(case.knowledge_snapshot_id)
        ids = sorted(case.expected_evidence_ids)
        prepared[case.case_id] = output(
            case, records, answer=case.expected_answer,
            citations=tuple(Citation(evidence_id=kid, source_uri=records[kid].source_uri) for kid in ids),
            steps=tuple((kid,) for kid in ids), projects=case.expected_project_ids,
            clarification=("；".join(group.split("|")[0] for group in rubric["clarification_terms"]) + "？"
                           if rubric["clarification_terms"] else None),
            confirmation="synthetic-review" if case.expected_status == "needs_confirmation" else None,
        )
    return prepared


def test_fake_end_to_end_pair_metrics_reports_and_comparison(dataset, tmp_path):
    runner = FixtureRunner(prepared_fixtures(dataset, "update"))
    folder = tmp_path / "framework"
    summary = run_evaluation(dataset, runner, split="update", output=folder,
                             method="Fake", model="fixture", formal=False)
    assert summary["configuration"]["mode"] == "framework_smoke"
    assert summary["overall"]["metrics"]["regression_pass_rate"] == {"value": 1.0, "n": 10}
    assert summary["overall"]["metrics"]["clarification_accuracy"] == {"value": None, "n": 0}
    assert summary["overall"]["metrics"]["token_usage"]["value"]["total_tokens"] == 60
    rows = [json.loads(line) for line in (folder / "cases.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 20
    assert "120元" in {row["observation"]["response"]["answer"].split("为")[-1].rstrip("。")
                      for row in rows}
    with (folder / "cases.csv").open(encoding="utf-8", newline="") as handle:
        assert len(list(csv.DictReader(handle))) == 20
    other = tmp_path / "failed"
    failures = {rows[0]["case_id"]: TimeoutError("sensitive body"),
                rows[1]["case_id"]: ModelError(ModelErrorCode.TRANSPORT)}
    failed = run_evaluation(dataset, FixtureRunner(runner.prepared, failures), split="update",
                            output=other, method="Fake", model="fixture", formal=False)
    assert failed["overall"]["failure_counts"]["timeout"] == 1
    assert failed["overall"]["failure_counts"]["model_transport"] == 1
    assert "sensitive body" not in (other / "cases.jsonl").read_text(encoding="utf-8")
    assert compare([folder, other])["runs"][1]["metrics"]["overall"]["regression_pass_rate"][
        "delta_from_first"] < 0


def test_formal_mode_rejects_preflight_and_observed_fake(dataset, tmp_path):
    runner = FixtureRunner(prepared_fixtures(dataset, "dev"))
    directory = tmp_path / "formal"
    kwargs = dict(split="dev", output=directory, method="baseline", model="fixture")
    with pytest.raises(FakeProvenanceError):
        run_evaluation(dataset, runner, **kwargs)
    assert not runner.called and not directory.exists()
    runner.configured_origins = frozenset()
    with pytest.raises(FakeProvenanceError):
        run_evaluation(dataset, runner, **kwargs)
    assert runner.called and not directory.exists()


def test_judge_input_review_and_failure_are_separate_from_runner(dataset, tmp_path):
    case = next(case for case in dataset.load("dev") if case.expected_answer)
    dataset.rubrics[case.case_id]["judge_mode"] = "semantic"

    class Judge:
        configured_origins = FAKE
        should_fail = False

        def assess(self, item):
            assert item.case.case_id == case.case_id
            assert item.case.expected_answer and len(item.evidence) == len(case.expected_evidence_ids)
            if self.should_fail:
                raise RuntimeError("unreviewed model body")
            return JudgeVerdict(correct=False, reason="Synthetic review fixture", model_origins=FAKE)

    runner = FixtureRunner(prepared_fixtures(dataset, "dev"))
    judge = Judge()
    kwargs = dict(split="dev", method="Fake", model="fixture", formal=False, judge=judge)
    initial = tmp_path / "initial"
    run_evaluation(dataset, runner, output=initial, **kwargs)
    parsed = json.loads((initial / "reviews.json").read_text(encoding="utf-8"))
    assert parsed[case.case_id]["source"] == "judge"
    parsed[case.case_id].update(correct=True, reason="已人工复查正式证据。")
    reviewed = tmp_path / "reviewed"
    run_evaluation(dataset, runner, output=reviewed, reviews=parsed, **kwargs)
    final = json.loads((reviewed / "reviews.json").read_text(encoding="utf-8"))
    assert final[case.case_id]["source"] == "human" and final[case.case_id]["correct"]
    judge.should_fail = True
    failed = tmp_path / "judge-failed"
    summary = run_evaluation(dataset, runner, output=failed, **kwargs)
    assert summary["overall"]["failure_counts"]["judge_error"] == 1
    assert "unreviewed model body" not in (failed / "cases.jsonl").read_text(encoding="utf-8")
