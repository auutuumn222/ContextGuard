"""SQLite implementation of the public governance protocol."""

from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter
from uuid import uuid4

from pydantic import TypeAdapter

from contextguard.contracts import (
    AccessDenied, BackendError, FeedbackStatus as F, KnowledgeRecord, KnowledgeStatus,
    PreparedSnapshot, PublicationRecord, PublicationStatus as P, WriteConflict,
)
from contextguard.contracts.common import Timestamp
from contextguard.knowledge.versions import plan_changes

from .artifacts import SnapshotArtifacts
from .feedback import FeedbackIntake
from .regression import deterministic_checks
from .release import SQLiteSnapshotRelease
from .storage import WorkflowStore, next_timestamp, now, updated


@dataclass(frozen=True)
class GovernancePermissions:
    reviewers: frozenset[str]
    publishers: frozenset[str]
    global_reviewers: frozenset[str] = frozenset()
    global_publishers: frozenset[str] = frozenset()


class SQLiteGovernance(FeedbackIntake):
    """All callers provide server-owned identities. Clients never supply gate results."""

    def __init__(
        self, workspace: Path, artifacts: SnapshotArtifacts, permissions: GovernancePermissions,
        *, agent_regression=None, require_agent_regression: bool = True,
    ):
        self.artifacts = artifacts
        self.permissions = permissions
        self.agent_regression = agent_regression
        self.require_agent_regression = require_agent_regression
        self.store = WorkflowStore(workspace / "governance.sqlite")
        self.release = SQLiteSnapshotRelease(self)

    def initialize(self, snapshot_id: str, records: tuple[KnowledgeRecord, ...]):
        with self.store.transaction(write=True) as db:
            initial = db.optional("pointer", "initial")
            if initial:
                if initial["snapshot_id"] != snapshot_id:
                    raise WriteConflict("workspace has a different initial snapshot")
                return
            self._bind(db, *self.artifacts.bootstrap(snapshot_id, records))
            db.put("pointer", "initial", {"snapshot_id": snapshot_id})
            db.put("served", snapshot_id, {"snapshot_id": snapshot_id})
            db.activate(snapshot_id)

    @staticmethod
    def _bind(db, candidate, metrics):
        db.put("artifacts", candidate.snapshot_id, {"binding": candidate.model_dump(mode="json"), "metrics": metrics})

    @staticmethod
    def _binding(db, snapshot_id):
        raw = db.get("artifacts", snapshot_id)
        return PreparedSnapshot.model_validate(raw["binding"]), raw["metrics"]

    @property
    def active_snapshot_id(self):
        with self.store.transaction() as db:
            return db.active()

    @contextmanager
    def open_active(self):
        """Pin a coherent bundle once at query admission."""
        with self.store.transaction() as db:
            binding = self._binding(db, db.active())
        with self.artifacts.open([binding]) as resources:
            yield binding[0].snapshot_id, resources

    def _govern(self, actor, project, *, release=False):
        self.artifacts.rules.authorize_projects(actor, frozenset({project}) if project else frozenset())
        if project:
            roles = self.permissions.publishers if release else self.permissions.reviewers
        else:
            roles = self.permissions.global_publishers if release else self.permissions.global_reviewers
        if actor.role not in roles:
            raise AccessDenied("governance operation denied")

    def _visible(self, actor, project):
        try:
            self._govern(actor, project)
        except AccessDenied:
            self._govern(actor, project, release=True)

    @staticmethod
    def _change(db, change_id):
        raw = db.get("change", change_id)
        return PublicationRecord.model_validate(raw["record"]), raw

    @staticmethod
    def _save_change(db, record, raw):
        db.put("change", record.change_id, {**raw, "record": record.model_dump(mode="json")})

    def _feedback_change(self, db, feedback_id):
        return self._change(db, db.get("feedback_change", feedback_id)["id"])

    def propose(self, feedback_id, *, actor, expected_snapshot_id, proposed_versions):
        with self.store.transaction(write=True) as db:
            feedback, details = self._feedback(db, feedback_id)
            project = feedback.project_id
            self._govern(actor, project)
            if feedback.status != F.SUBMITTED or db.active() != expected_snapshot_id:
                raise WriteConflict("feedback or serving snapshot has changed")
            if not proposed_versions or len({r.knowledge_id for r in proposed_versions}) != len(proposed_versions):
                raise ValueError("a proposal requires distinct knowledge versions")
            versions = tuple(KnowledgeRecord.model_validate(row.model_dump()) for row in proposed_versions)
            base = {r.knowledge_id: r for r in self.artifacts.list_records(snapshot_id=expected_snapshot_id)}
            affected = set()
            for version in versions:
                if version.project_id != project or actor.role not in version.allowed_roles:
                    raise AccessDenied("proposed version is outside the review scope")
                self.artifacts.rules.validate_roles(version)
                previous = base.get(version.knowledge_id)
                if previous is not None:
                    if version.status != KnowledgeStatus.REVOKED:
                        raise WriteConflict("an existing version may only be revoked")
                elif version.status == KnowledgeStatus.ACTIVE:
                    if version.supersedes:
                        previous = base.get(version.supersedes)
                        if previous is None:
                            raise WriteConflict("replacement predecessor must exist in the base")
                else:
                    raise WriteConflict("new proposals require a formal active version")
                if previous is not None:
                    if (
                        previous.project_id != project or previous.allowed_roles != version.allowed_roles
                        or previous.topic != version.topic
                    ):
                        raise AccessDenied("revisions must preserve their scope, topic and ACL")
                    affected.add(previous.knowledge_id)
            if feedback.previous_knowledge_id and feedback.previous_knowledge_id not in affected:
                raise WriteConflict("proposal must address the referenced version")
            if not plan_changes(base, versions):
                raise WriteConflict("proposal must change the knowledge snapshot")
            change_id = uuid4().hex
            event = db.audit("proposed", actor, project, feedback_id=feedback_id, change_id=change_id,
                             base_snapshot_id=expected_snapshot_id)
            record = PublicationRecord(
                change_id=change_id, feedback_id=feedback_id, base_snapshot_id=expected_snapshot_id,
                proposed_knowledge_ids=tuple(r.knowledge_id for r in versions),
                status=P.PENDING, audit_event_id=event,
            )
            self._save_change(db, record, {
                "project_id": project, "versions": [row.model_dump(mode="json") for row in versions],
            })
            db.put("feedback_change", feedback_id, {"id": change_id})
            self._save_feedback(db, updated(
                feedback, status=F.IN_REVIEW, owner_id=actor.user_id, updated_at=next_timestamp(feedback),
                proposed_knowledge_id=record.proposed_knowledge_ids[0],
            ), details)
            return record

    @staticmethod
    def _expect(record, expected):
        if record.updated_at != TypeAdapter(Timestamp).validate_python(expected):
            raise WriteConflict("feedback has changed")

    def _review(self, db, feedback, details, actor, approved, at, note):
        project = feedback.project_id
        self._govern(actor, project)
        if feedback.status not in {F.SUBMITTED, F.IN_REVIEW}:
            raise WriteConflict("feedback is no longer awaiting review")
        change, raw = self._feedback_change(db, feedback.feedback_id) if feedback.status == F.IN_REVIEW else (None, None)
        if approved and (change is None or change.base_snapshot_id != db.active()):
            raise WriteConflict("approval requires a staged proposal against the serving snapshot")
        reviewed_at = TypeAdapter(Timestamp).validate_python(at)
        if reviewed_at < feedback.updated_at or reviewed_at > now():
            raise WriteConflict("review time is outside the current workflow interval")
        note = note or ("Approved the staged proposal." if approved else "Rejected the proposed correction.")
        outcome = updated(
            feedback, status=F.APPROVED if approved else F.REJECTED, review_note=note,
            reviewer_id=actor.user_id, reviewed_at=reviewed_at, updated_at=next_timestamp(feedback),
        )
        event = db.audit(
            outcome.status, actor, project, reason=outcome.review_note, feedback_id=feedback.feedback_id,
            change_id=change.change_id if change else None, reviewed_at=reviewed_at.isoformat(),
        )
        self._save_feedback(db, outcome, details)
        if change:
            change = updated(change, reviewer_id=actor.user_id, audit_event_id=event,
                             status=P.APPROVED if approved else P.REJECTED)
            self._save_change(db, change, raw)
        return outcome, change

    def review(self, feedback_id, *, actor, approved, reviewed_at, expected_updated_at, note=None):
        with self.store.transaction(write=True) as db:
            feedback, details = self._feedback(db, feedback_id)
            self._govern(actor, feedback.project_id)
            self._expect(feedback, expected_updated_at)
            return self._review(db, feedback, details, actor, approved, reviewed_at, note)[0]

    def review_change(self, change_id, *, actor, approved, at, note=None):
        with self.store.transaction(write=True) as db:
            change, raw = self._change(db, change_id)
            self._govern(actor, raw["project_id"])
            if change.status != P.PENDING:
                raise WriteConflict("change is no longer awaiting review")
            feedback, details = self._feedback(db, change.feedback_id)
            return self._review(db, feedback, details, actor, approved, at, note)[1]

    def reopen_failed(self, change_id, *, actor, reason):
        """Return failed feedback to the queue and require a fresh proposal and approval."""
        if not reason.strip():
            raise ValueError("reopening requires a reason")
        with self.store.transaction(write=True) as db:
            failed, raw = self._change(db, change_id)
            project = raw["project_id"]
            self._govern(actor, project)
            feedback, details = self._feedback(db, failed.feedback_id)
            current, _ = self._feedback_change(db, feedback.feedback_id)
            if failed != current or failed.status != P.FAILED or feedback.status != F.APPROVED:
                raise WriteConflict("only the current failed change can be reopened")
            result = updated(
                feedback, status=F.SUBMITTED, owner_id=None, reviewer_id=None, reviewed_at=None,
                review_note=None, proposed_knowledge_id=None, updated_at=next_timestamp(feedback),
            )
            self._save_feedback(db, result, details)
            db.audit("reopened", actor, project, change_id=change_id, feedback_id=feedback.feedback_id,
                     reason=reason, report_id=failed.regression_report_id)
            return result

    def list_pending_feedback(self, actor):
        with self.store.transaction() as db:
            result = []
            for raw in db.rows("feedback"):
                record = self._feedback_record(raw)
                if record.status != F.SUBMITTED:
                    continue
                try:
                    self._govern(actor, record.project_id)
                except AccessDenied:
                    continue
                # A queue entry points to the source without copying the original answer.
                result.append({"feedback_id": record.feedback_id, "project_id": record.project_id,
                               "status": record.status, "kind": raw["kind"]})
            return tuple(result)

    def _record_gate(self, db, change, raw, report, actor):
        report_id = uuid4().hex
        project = raw["project_id"]
        db.put("report", report_id, {
            "report_id": report_id, "change_id": change.change_id, "project_id": project,
            "base_snapshot_id": change.base_snapshot_id, "agent_required": self.require_agent_regression,
            "candidate": change.candidate.model_dump(mode="json") if change.candidate else None, **report,
        })
        state = P.VALIDATED if report["passed"] else P.FAILED
        event = db.audit(state, actor, project, change_id=change.change_id, report_id=report_id)
        result = updated(
            change, status=state, audit_event_id=event, regression_report_id=report_id,
            regression_passed=report["passed"],
        )
        self._save_change(db, result, raw)
        feedback, details = self._feedback(db, change.feedback_id)
        self._save_feedback(db, updated(feedback, updated_at=next_timestamp(feedback)), details)
        return result

    def validate_change(self, change_id, *, actor):
        with self.store.transaction() as db:
            change, raw = self._change(db, change_id)
            self._govern(actor, raw["project_id"])
            if change.status != P.APPROVED:
                raise WriteConflict("only approved changes can enter regression")
        if change.candidate is None:
            try:
                self.release.prepare(actor=actor, change=change)
            except BackendError:
                failed = self.get_change(change_id, actor=actor)
                if failed.status != P.FAILED:
                    raise
                return failed
        with self.store.transaction() as db:
            change, raw = self._change(db, change_id)
            if change.status != P.APPROVED or db.active() != change.base_snapshot_id:
                raise WriteConflict("change or serving base moved during preparation")
            before = self._binding(db, change.base_snapshot_id)
            after = self._binding(db, change.candidate.snapshot_id)
        started = perf_counter()
        report = {"passed": False, "before": before[1], "after": after[1]}
        try:
            versions = tuple(KnowledgeRecord.model_validate(row) for row in raw["versions"])
            with self.artifacts.open([before, after]) as resources:
                report["deterministic"] = deterministic_checks(
                    self.artifacts, resources[before[0].snapshot_id], resources[after[0].snapshot_id], versions,
                )
                safe = all(report["deterministic"]["checks"].values())
                if safe and self.agent_regression:
                    agent = self.agent_regression(self.artifacts, resources, before[0], after[0])
                    report["agent"] = agent
                    safe = agent.get("passed") is True and (
                        not self.require_agent_regression or agent.get("provenance") == "live"
                    )
                elif safe and self.require_agent_regression:
                    safe = False
                    report["agent"] = {"passed": False, "reason": "required_agent_regression_unavailable"}
                report["passed"] = safe
        except Exception as exc:
            report["error"] = type(exc).__name__
        report["duration_ms"] = (perf_counter() - started) * 1000
        with self.store.transaction(write=True) as db:
            current, _ = self._change(db, change_id)
            if change != current:
                raise WriteConflict("change moved during regression")
            if db.active() != change.base_snapshot_id:
                report.update(passed=False, error="stale_serving_base")
            return self._record_gate(db, change, raw, report, actor)

    def apply(self, feedback_id, *, actor, expected_updated_at):
        with self.store.transaction(write=True) as db:
            feedback, _ = self._feedback(db, feedback_id)
            self._govern(actor, feedback.project_id, release=True)
            self._expect(feedback, expected_updated_at)
            return self.release._activate(db, actor, *self._feedback_change(db, feedback_id))[1]

    def rollback(self, feedback_id, *, actor, expected_updated_at):
        with self.store.transaction(write=True) as db:
            feedback, _ = self._feedback(db, feedback_id)
            self._govern(actor, feedback.project_id, release=True)
            self._expect(feedback, expected_updated_at)
            return self.release._rollback(
                db, actor, *self._feedback_change(db, feedback_id), db.active(), None, "Requested rollback.",
            )[1]

    def get_change(self, change_id, *, actor):
        with self.store.transaction() as db:
            change, raw = self._change(db, change_id)
            self._visible(actor, raw["project_id"])
            return change

    def change_detail(self, change_id, *, actor):
        with self.store.transaction() as db:
            change, raw = self._change(db, change_id)
            self._visible(actor, raw["project_id"])
            feedback, _ = self._feedback(db, change.feedback_id)
            visible_versions = tuple(
                KnowledgeRecord.model_validate(row) for row in raw["versions"] if actor.role in row["allowed_roles"]
            )
            return {"publication": change, "proposed_versions": visible_versions, "status": feedback.status}

    def _list(self, actor, statuses):
        with self.store.transaction() as db:
            visible = []
            for raw in db.rows("change"):
                change = PublicationRecord.model_validate(raw["record"])
                if change.status in statuses:
                    try:
                        self._visible(actor, raw["project_id"])
                    except AccessDenied:
                        continue
                    visible.append(change)
            return tuple(visible)

    def list_pending_changes(self, actor):
        return self._list(actor, {P.PENDING, P.APPROVED, P.VALIDATED})

    def list_publications(self, actor):
        return self._list(actor, set(P) - {P.PENDING})

    def get_regression_result(self, actor, *, report_id):
        with self.store.transaction() as db:
            report = db.get("report", report_id)
            self._visible(actor, report["project_id"])
            return report

    def audit_history(self, actor):
        with self.store.transaction() as db:
            result = []
            for event in db.audit_history():
                try:
                    self._visible(actor, event["project_id"])
                except AccessDenied:
                    continue
                result.append(event)
            return tuple(result)
