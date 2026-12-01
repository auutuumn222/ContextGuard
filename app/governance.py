"""Explicit demo-only feedback service with process-local submit/review records."""

from dataclasses import dataclass, replace
from threading import RLock

from contextguard.contracts import AccessDenied, FeedbackStatus, RecordNotFound, WriteConflict


@dataclass(frozen=True)
class ReviewContext:
    session_owner: str
    question: str
    answer: str | None
    snapshot: str
    knowledge_ids: tuple[str, ...]
    evidence_ids: tuple[str, ...]
    original_rules: tuple[dict, ...]


class FakeGovernanceService:
    """Only submit and review are simulated. There is no simulated release."""

    def __init__(self):
        self.records = {}
        self.context = {}
        self.lock = RLock()

    @staticmethod
    def _authorize(actor, project_id, *, review=False):
        if ((project_id is not None and project_id not in actor.allowed_projects)
                or (review and actor.role != "knowledge_maintainer")):
            raise AccessDenied()

    def submit(self, feedback, *, actor):
        self._authorize(actor, feedback.project_id)
        if feedback.submitted_by != actor.user_id or feedback.status != FeedbackStatus.SUBMITTED:
            raise AccessDenied()
        with self.lock:
            if feedback.feedback_id in self.records:
                raise WriteConflict()
            self.records[feedback.feedback_id] = feedback
        return feedback

    def attach(self, feedback_id, context):
        with self.lock:
            self.context[feedback_id] = context

    def _lookup(self, feedback_id, actor):
        feedback = self.records.get(feedback_id)
        if feedback is None:
            raise RecordNotFound()
        self._authorize(actor, feedback.project_id, review=True)
        return feedback

    def review(self, feedback_id, *, actor, approved, reviewed_at, expected_updated_at, note=None):
        with self.lock:
            feedback = self._lookup(feedback_id, actor)
            if feedback.updated_at != expected_updated_at or feedback.status != FeedbackStatus.SUBMITTED:
                raise WriteConflict()
            reviewed = feedback.model_copy(update={
                "status": FeedbackStatus.APPROVED if approved else FeedbackStatus.REJECTED,
                "reviewed_at": reviewed_at, "updated_at": reviewed_at,
                "reviewer_id": actor.user_id, "review_note": note,
            })
            self.records[feedback_id] = reviewed
            return reviewed

    def own(self, actor):
        with self.lock:
            return tuple(record for key, record in self.records.items()
                         if record.submitted_by == actor.user_id and key in self.context
                         and self.context[key].session_owner == actor.session_id
                         and (record.project_id is None or record.project_id in actor.allowed_projects))

    def queue(self, actor):
        self._authorize(actor, None, review=True)
        with self.lock:
            return tuple((record, self.context[key]) for key, record in self.records.items()
                         if key in self.context and (record.project_id is None or
                                                     record.project_id in actor.allowed_projects))

    def review_context(self, feedback_id, actor):
        with self.lock:
            self._lookup(feedback_id, actor)
            context = self.context.get(feedback_id)
            if context is None:
                raise RecordNotFound()
            return context

    def pending(self, actor):
        self._authorize(actor, None, review=True)
        return ()

    publications = pending

    def regression(self, actor, report_id):
        self._authorize(actor, None, review=True)
        raise RecordNotFound()

    def _unavailable(self, *args, **kwargs):
        from .service import GovernanceUnavailable
        raise GovernanceUnavailable()

    propose = review_change = validate_change = apply = rollback = _unavailable
