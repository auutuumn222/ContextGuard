"""Reproduce the synthetic feedback workflow with a bounded real ModelScope budget."""

import argparse
import json
import re
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from contextguard.application import AgentApplication, V1_MODEL, v1_settings
from contextguard.contracts import (
    BenchmarkCase, FeedbackRecord, ModelError, ModelErrorCode, PublicationStatus, UserContext,
)
from contextguard.evaluation import Dataset
from contextguard.evaluation.integration.agent import AgentEvaluationRunner
from contextguard.evaluation.integration.phase2c_report import write_json
from contextguard.feedback.agent_regression import AgentCheck, AgentRegression, observe_case
from contextguard.feedback.artifacts import SnapshotArtifacts
from contextguard.feedback.feedback import FeedbackKind
from contextguard.feedback.service import GovernancePermissions, SQLiteGovernance
from contextguard.feedback.storage import encode, now
from contextguard.harness.runtime import NativeOpenAICompatibleProvider
from contextguard.knowledge import KnowledgeAccessRules
from contextguard.observability import JSONLTraceRecorder
from contextguard.retrieval import BGEEmbeddingProvider, EmbeddingSettings


ROOT = Path(__file__).resolve().parents[2]
MERCHANT = "merchant_growth"
GROWTH = "user_growth"
AT = datetime.fromisoformat("2026-07-20T09:00:00+08:00")
HISTORICAL = datetime.fromisoformat("2026-07-13T09:00:00+08:00")
CURRENT_QUESTION = "商家增长项目中，新商家完成首单后，单店首单补贴是多少元？"


def identity(preset, project=MERCHANT):
    role = {"operator": "operator", "reviewer": "knowledge_maintainer", "publisher": "project_manager"}[preset]
    return UserContext(
        user_id=f"feedback-demo-{preset}-{project}", session_id=f"feedback-demo-{preset}-{project}",
        role=role, allowed_projects={project}, current_project=project,
    )


class DemoBudget:
    def __init__(self, workspace, limit):
        self.path = workspace / "api-budget.sqlite"
        self.limit = limit
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS request (id INTEGER PRIMARY KEY, admitted_at TEXT NOT NULL)")

    @property
    def used(self):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute("SELECT count(*) FROM request").fetchone()[0]

    def charge(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT count(*) FROM request").fetchone()[0] >= self.limit:
                raise ModelError(ModelErrorCode.REQUEST_BUDGET)
            db.execute("INSERT INTO request(admitted_at) VALUES (?)", (now().isoformat(),))


def fact(record, field):
    match = re.search(re.escape(field) + r"[:：]\s*([^。\n]+)", record.content)
    if not match:
        raise ValueError("fixture record is missing its required fact")
    return match.group(1).strip()


class Demo:
    def __init__(self, data, workspace, max_requests):
        self.dataset = Dataset(data)
        self.workspace = workspace
        self.reviewer = identity("reviewer")
        self.publisher = identity("publisher")
        self.user = identity("operator")
        events = json.loads((data / "benchmark/replays.json").read_text(encoding="utf-8"))["changes"]
        self.event = next(row for row in events if row["topic"] == "m_subsidy")
        self.before = self.dataset.snapshots.load(self.event["before_snapshot"])
        self.after = self.dataset.snapshots.load(self.event["after_snapshot"])
        self.old = self.before[self.event["closed_version_id"]]
        self.new = self.after[self.event["new_version_id"]]
        self.field = "单店首单补贴"
        all_records = list(self.before.values())
        roles = {role for row in all_records for role in row.allowed_roles}
        rules = KnowledgeAccessRules(
            projects={row.project_id for row in all_records if row.project_id}, roles=roles,
            project_publishers={self.publisher.role}, global_publishers=set(),
        )
        self.artifacts = SnapshotArtifacts(workspace, rules, BGEEmbeddingProvider(EmbeddingSettings()))
        self.service = SQLiteGovernance(workspace, self.artifacts, GovernancePermissions(
            frozenset({self.reviewer.role}), frozenset({self.publisher.role}),
        ))
        self.trace = JSONLTraceRecorder(workspace / "agent.trace.jsonl")
        self.budget = DemoBudget(workspace, max_requests)

    @contextmanager
    def provider(self):
        with NativeOpenAICompatibleProvider(v1_settings(), request_gate=self.budget.charge) as provider:
            yield provider

    def initialize(self):
        self.service.initialize(self.event["before_snapshot"], tuple(self.before.values()))

    def store_case(self, row):
        with (self.workspace / "answers.jsonl").open("a", encoding="utf-8") as output:
            output.write(encode(row) + "\n")

    def check(self, label, snapshot, record, *, historical=False):
        at = HISTORICAL if historical else AT
        field = self.field
        question = CURRENT_QUESTION
        alternates = ()
        forbidden = set()
        if record in (self.old, self.new):
            alternative = self.new if record == self.old else self.old
            alternates = ({"field": field, "value": fact(alternative, field), "evidence_id": alternative.knowledge_id},)
            forbidden = {alternative.knowledge_id}
            if historical:
                question = "商家增长项目在 2026-07-13 当时，单店首单补贴是多少元？"
        else:
            field = "首购券面额"
            question = "用户增长项目的首购券面额是多少？"
        case = BenchmarkCase(
            case_id=label, category="feedback_development", question=question, as_of=at,
            knowledge_snapshot_id=snapshot, user_context=identity("operator", record.project_id),
            expected_status="answered", expected_evidence_ids={record.knowledge_id},
            expected_project_ids={record.project_id}, forbidden_evidence_ids=forbidden,
            tags={"historical", "snapshot_replay"} if historical else {"snapshot_replay"},
        )
        return AgentCheck(case, field, fact(record, field), alternates)

    def plan(self, resources, before, after):
        expected = {**self.before, self.old.knowledge_id: self.after[self.old.knowledge_id],
                    self.new.knowledge_id: self.new}
        if resources[after.snapshot_id].corpus.records != expected:
            raise ValueError("candidate differs from the verified business event")
        stable = max((r for r in self.before.values() if r.topic == "u_coupon"
                      and r.document_id == self.before["u_coupon-v1"].document_id and r.status == "active"
                      and r.effective_from <= AT and (r.effective_to is None or AT < r.effective_to)),
                     key=lambda r: r.effective_from)
        return (
            self.check("dev-before", before.snapshot_id, self.old),
            self.check("dev-candidate", after.snapshot_id, self.new),
            self.check("dev-historical", after.snapshot_id, self.old, historical=True),
            self.check("dev-unrelated-before", before.snapshot_id, stable),
            self.check("dev-unrelated-after", after.snapshot_id, stable),
        )

    def ask(self, provider, label, *, require_pass=True):
        with self.service.open_active() as (snapshot, resources):
            record = self.new if self.new.knowledge_id in resources[snapshot].corpus.records else self.old
            app = AgentApplication(self.artifacts, resources, provider, self.trace)
            try:
                runner = AgentEvaluationRunner(app)
                request, turn, result = observe_case(runner, resources, self.check(label, snapshot, record))
                # Use actual successful retrieval events and omit trace data from public feedback fields.
                evidence = frozenset(key for step in turn.trace if step.event_type == "retrieval"
                                     and step.metadata.error_code is None for key in step.output_summary.evidence_ids)
            finally:
                app.close()
        result["query_id"] = request.query_id
        self.store_case(result)
        if not result["passed"] and require_pass:
            raise RuntimeError(f"{label} failed evaluator_v2")
        if turn.response.status not in {"error", "access_denied"}:
            self.service.register_turn(request, turn.response, snapshot_id=snapshot, evidence_ids=evidence)
        return result

    def submit(self, query_id, trace_id):
        timestamp = now()
        return self.service.submit(FeedbackRecord(
            feedback_id=uuid4().hex, submitted_by=self.user.user_id, original_query_id=query_id,
            original_trace_id=trace_id, project_id=MERCHANT, status="submitted", previous_knowledge_id=self.old.knowledge_id,
            correction="首单补贴口径已更新，请核对修订通知。",
            evidence_uris=(self.new.source_uri,), created_at=timestamp, updated_at=timestamp,
        ), actor=self.user, kind=FeedbackKind.OUTDATED)

    def propose(self, feedback_id):
        return self.service.propose(
            feedback_id, actor=self.reviewer, expected_snapshot_id=self.service.active_snapshot_id,
            proposed_versions=(self.new,),
        )

    def review(self, change_id, approved, reason):
        return self.service.review_change(change_id, actor=self.reviewer, approved=approved, at=now(), note=reason)

    def validate(self, provider, change_id):
        self.service.agent_regression = AgentRegression(provider, self.trace, self.plan, record_case=self.store_case)
        return self.service.validate_change(change_id, actor=self.reviewer)

    def finish(self, error):
        answers = self.workspace / "answers.jsonl"
        rows = [json.loads(line) for line in answers.read_text(encoding="utf-8").splitlines()] if answers.exists() else []
        tokens = [row["token_usage"] for row in rows if row["token_usage"] is not None]
        publications = self.service.list_publications(self.reviewer)
        write_json(self.workspace, "report.json", {
            "mode": "live_development", "model": V1_MODEL, "action_mode": "json", "thinking": False,
            "event": self.event, "dataset_version": self.dataset.snapshots.version,
            "base_dataset_sha256": self.dataset.snapshots.fingerprint(self.event["before_snapshot"]),
            "reference_dataset_sha256": self.dataset.snapshots.fingerprint(self.event["after_snapshot"]),
            "embedding_fingerprint": self.artifacts.embedding.fingerprint,
            "active_snapshot_id": self.service.active_snapshot_id, "error": error,
            "api_requests": self.budget.used, "api_limit": self.budget.limit,
            "missing_usage_calls": sum(row["missing_usage_calls"] for row in rows),
            "token_usage": {key: sum(value[key] for value in tokens) for key in tokens[0]} if tokens else None,
            "audit": self.service.audit_history(self.reviewer),
            "changes": [row.model_dump(mode="json") for row in publications],
            "regressions": [self.service.get_regression_result(self.reviewer, report_id=row.regression_report_id)
                            for row in publications if row.regression_report_id],
            "answers": rows,
        })

    def run(self, retry_change=None):
        error = None
        try:
            with self.provider() as provider:
                if retry_change:
                    feedback = self.service.reopen_failed(
                        retry_change, actor=self.reviewer, reason="修正开发对照记录的选择后申请重新审批。",
                    )
                else:
                    before = self.ask(provider, "initial-serving")
                    feedback = self.submit(before["query_id"], before["response"]["trace_id"])
                    self.ask(provider, "unapproved-serving")
                change = self.propose(feedback.feedback_id)
                approved = self.review(change.change_id, True, "已核对合成修订通知、权限与生效时间。")
                self.service.release.prepare(actor=self.reviewer, change=approved)
                validated = self.validate(provider, change.change_id)
                if validated.status != PublicationStatus.VALIDATED:
                    raise RuntimeError("candidate did not pass the release gate")
                published = self.service.release.activate(actor=self.publisher, change=validated)
                try:
                    self.ask(provider, "published-serving")
                finally:
                    self.service.release.rollback(
                        actor=self.publisher, change_id=published.change_id,
                        expected_snapshot_id=published.candidate.snapshot_id,
                        reason="演示回退到已验收的上一套快照及索引。",
                    )
                self.ask(provider, "rolled-back-serving")
        except Exception as exc:
            error = {"type": type(exc).__name__, "reason": str(exc) if isinstance(exc, RuntimeError) else None}
            raise
        finally:
            self.finish(error)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--max-requests", type=int, choices=range(1, 61), default=60, metavar="1..60")
    subs = parser.add_subparsers(dest="action", required=True)
    for name in ("init", "run", "ask", "queue", "history", "feedback"):
        subs.add_parser(name)
    submit = subs.add_parser("submit")
    submit.add_argument("--query-id", required=True)
    submit.add_argument("--trace-id", required=True)
    propose = subs.add_parser("propose")
    propose.add_argument("feedback_id")
    retry = subs.add_parser("retry")
    retry.add_argument("change_id")
    report = subs.add_parser("report")
    report.add_argument("report_id")
    for name in ("approve", "reject", "prepare", "validate", "publish", "rollback"):
        command = subs.add_parser(name)
        command.add_argument("change_id")
        if name in ("approve", "reject", "rollback"):
            command.add_argument("--reason", required=True)
        if name == "rollback":
            command.add_argument("--expected-snapshot", required=True)
            command.add_argument("--target")
    args = parser.parse_args()
    workspace = args.workspace.resolve()
    data = ROOT / "data"
    if workspace.is_relative_to(data.resolve()):
        parser.error("workspace must be outside the fixed data tree")
    if args.action == "run" and (workspace / "governance.sqlite").exists():
        parser.error("run requires a fresh workspace")
    demo = Demo(data, workspace, args.max_requests)
    service = demo.service
    action = args.action
    if action in {"init", "run"}:
        demo.initialize()
        if action == "run":
            demo.run()
        result = {"active_snapshot_id": service.active_snapshot_id}
    elif action == "feedback":
        result = [row.model_dump(mode="json") for row in service.list_feedback(demo.user)]
    elif action == "queue":
        result = {
            "feedback": service.list_pending_feedback(demo.reviewer),
            "changes": [row.model_dump(mode="json") for row in service.list_pending_changes(demo.reviewer)],
        }
    elif action == "history":
        result = service.audit_history(demo.reviewer)
    elif action == "report":
        result = service.get_regression_result(demo.reviewer, report_id=args.report_id)
    elif action == "retry":
        demo.run(retry_change=args.change_id)
        result = {"active_snapshot_id": service.active_snapshot_id}
    elif action in {"ask", "validate"}:
        with demo.provider() as provider:
            if action == "ask":
                result = demo.ask(provider, "interactive-serving", require_pass=False)
            else:
                result = demo.validate(provider, args.change_id).model_dump(mode="json")
    elif action == "submit":
        result = demo.submit(args.query_id, args.trace_id).model_dump(mode="json")
    elif action == "propose":
        result = demo.propose(args.feedback_id).model_dump(mode="json")
    elif action in {"approve", "reject"}:
        result = demo.review(args.change_id, action == "approve", args.reason).model_dump(mode="json")
    else:
        change = service.get_change(args.change_id, actor=demo.reviewer)
        if action == "prepare":
            result = service.release.prepare(actor=demo.reviewer, change=change)
        elif action == "publish":
            result = service.release.activate(actor=demo.publisher, change=change)
        else:
            result = service.release.rollback(
                actor=demo.publisher, change_id=change.change_id, expected_snapshot_id=args.expected_snapshot,
                target_snapshot_id=args.target, reason=args.reason,
            )
        result = result.model_dump(mode="json")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
