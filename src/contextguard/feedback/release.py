"""Private candidate preparation and checked activation of immutable bundles."""

from contextguard.contracts import BackendError, FeedbackStatus as F, KnowledgeRecord
from contextguard.contracts import PublicationRecord, PublicationStatus as P, WriteConflict

from .regression import rollback_checks
from .storage import next_timestamp, updated


class SQLiteSnapshotRelease:
    """SnapshotReleaseService implemented against the authoritative workflow journal."""

    def __init__(self, governance):
        self.governance = governance

    def prepare(self, *, actor, change):
        service = self.governance
        with service.store.transaction() as db:
            current, raw = service._change(db, change.change_id)
            project = raw["project_id"]
            service._govern(actor, project)
            if change != current or current.status != P.APPROVED or db.active() != change.base_snapshot_id:
                raise WriteConflict("candidate requires the stored, current approved change")
            if current.candidate:
                return current.candidate
        failure = None
        try:
            candidate, metrics = service.artifacts.build(
                current.base_snapshot_id, tuple(KnowledgeRecord.model_validate(r) for r in raw["versions"]),
            )
        except Exception as exc:
            failure = type(exc).__name__
        with service.store.transaction(write=True) as db:
            latest, _ = service._change(db, change.change_id)
            if latest != current or db.active() != current.base_snapshot_id:
                raise WriteConflict("change or serving base moved during candidate build")
            if failure:
                service._record_gate(db, current, raw, {
                    "passed": False, "error": "candidate_build_failed", "error_type": failure,
                }, actor)
            else:
                service._bind(db, candidate, metrics)
                event = db.audit("prepared", actor, project, change_id=current.change_id,
                                 snapshot_id=candidate.snapshot_id, previous_snapshot_id=current.base_snapshot_id)
                service._save_change(db, updated(current, candidate=candidate, audit_event_id=event), raw)
        if failure:
            raise BackendError("candidate build failed; see the saved regression report")
        return candidate

    def activate(self, *, actor, change, reason=None):
        service = self.governance
        with service.store.transaction(write=True) as db:
            current, raw = service._change(db, change.change_id)
            service._govern(actor, raw["project_id"], release=True)
            if change != current:
                raise WriteConflict("publication record is stale")
            return self._activate(db, actor, current, raw, reason=reason)[0]

    def _activate(self, db, actor, change, raw, *, reason=None):
        service = self.governance
        if change.status != P.VALIDATED or db.active() != change.base_snapshot_id:
            raise WriteConflict("publication requires a validated change against the serving snapshot")
        feedback, details = service._feedback(db, change.feedback_id)
        if feedback.status != F.APPROVED or feedback.reviewer_id != change.reviewer_id:
            raise WriteConflict("review is no longer valid")
        report = db.get("report", change.regression_report_id)
        if (
            report["passed"] is not True or report["change_id"] != change.change_id
            or report["base_snapshot_id"] != change.base_snapshot_id
            or report["candidate"] != change.candidate.model_dump(mode="json")
            or (service.require_agent_regression and report.get("agent", {}).get("provenance") != "live")
        ):
            raise WriteConflict("candidate has no matching successful regression")
        candidate = change.candidate.snapshot_id
        binding = service._binding(db, candidate)
        if binding[0] != change.candidate:
            raise WriteConflict("artifact binding changed after regression")
        with service.artifacts.open([binding]):
            db.activate(candidate)
            db.put("served", candidate, {"snapshot_id": candidate})
            event = db.audit(
                "published", actor, raw["project_id"], change_id=change.change_id, feedback_id=change.feedback_id,
                previous_snapshot_id=change.base_snapshot_id, snapshot_id=candidate,
                report_id=change.regression_report_id, reason=reason,
            )
            outcome = updated(change, status=P.PUBLISHED, audit_event_id=event)
            service._save_change(db, outcome, raw)
            feedback = updated(
                feedback, status=F.APPLIED, applied_snapshot_id=candidate,
                applied_knowledge_id=change.proposed_knowledge_ids[0], updated_at=next_timestamp(feedback),
            )
            service._save_feedback(db, feedback, details)
        return outcome, feedback

    def rollback(self, *, actor, change_id, expected_snapshot_id, target_snapshot_id=None, reason="Requested rollback."):
        service = self.governance
        with service.store.transaction(write=True) as db:
            change, raw = service._change(db, change_id)
            service._govern(actor, raw["project_id"], release=True)
            return self._rollback(db, actor, change, raw, expected_snapshot_id, target_snapshot_id, reason)[0]

    def _rollback(self, db, actor, change, raw, expected, target, reason):
        service = self.governance
        if not reason.strip():
            raise ValueError("rollback requires a reason")
        if change.status != P.PUBLISHED or change.candidate.snapshot_id != expected or db.active() != expected:
            raise WriteConflict("rollback requires the expected active publication")
        target = target or change.base_snapshot_id
        lineage = {}
        for row in db.rows("change"):
            record = PublicationRecord.model_validate(row["record"])
            if record.status == P.PUBLISHED:
                lineage[record.candidate.snapshot_id] = (record, row)
        reverted = []
        cursor = expected
        while cursor != target:
            if cursor not in lineage:
                raise WriteConflict("rollback target must be an ancestor of the active snapshot")
            record, row = lineage[cursor]
            service._govern(actor, row["project_id"], release=True)
            reverted.append((record, row))
            cursor = record.base_snapshot_id
        if not reverted:
            raise WriteConflict("rollback target must be an earlier snapshot")
        with service.artifacts.open([service._binding(db, target)]) as resources:
            probes = rollback_checks(service.artifacts, resources[target], {
                row["project_id"] for _, row in reverted
            })
            if not all(probes.values()):
                raise BackendError("rollback target failed its safety checks")
            db.activate(target)
            results = []
            for record, row in reverted:
                event = db.audit(
                    "rolled_back", actor, row["project_id"], change_id=record.change_id,
                    feedback_id=record.feedback_id, snapshot_id=target, previous_snapshot_id=expected,
                    reason=reason, report_id=record.regression_report_id, retrieval_checks=probes,
                )
                outcome = updated(record, status=P.ROLLED_BACK, audit_event_id=event)
                service._save_change(db, outcome, row)
                feedback, details = service._feedback(db, record.feedback_id)
                feedback = updated(feedback, status=F.ROLLED_BACK, updated_at=next_timestamp(feedback))
                service._save_feedback(db, feedback, details)
                results.append((outcome, feedback))
        return results[0]
