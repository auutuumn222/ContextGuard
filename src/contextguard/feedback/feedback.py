"""Trusted turn receipts and categorized feedback records."""

from enum import StrEnum
from uuid import uuid4

from pydantic import TypeAdapter

from contextguard.contracts import AccessDenied, AgentResponse, FeedbackRecord, FeedbackStatus
from contextguard.contracts import QueryRequest, RecordNotFound, ResponseStatus, UserContext, WriteConflict
from contextguard.contracts.common import Timestamp
from contextguard.harness.session import PendingConfirmation
from contextguard.retrieval.corpus import digest

from .storage import now


class FeedbackKind(StrEnum):
    WRONG_ANSWER = "wrong_answer"
    OUTDATED = "outdated"
    MISSING = "missing"
    CONFLICT = "conflict"
    UNCLEAR_STATUS = "unclear_status"
    UNCLEAR_AUTHORITY = "unclear_authority"


class FeedbackIntake:
    """Methods shared by the SQLite governance service."""

    def register_turn(
        self, request: QueryRequest, response: AgentResponse, *, snapshot_id: str,
        evidence_ids: frozenset[str],
    ) -> None:
        """Trusted caller supplies evidence IDs observed in the authorized turn."""
        if response.status in {ResponseStatus.ERROR, ResponseStatus.ACCESS_DENIED}:
            raise AccessDenied("turn is unavailable for feedback")
        identity = request.user_context
        projects = frozenset(response.metadata.get("resolved_project_ids", ()))
        self.artifacts.rules.authorize_projects(identity, projects)
        with self.store.transaction(write=True) as db:
            if not db.optional("served", snapshot_id):
                raise AccessDenied("turn must use a serving snapshot")
            corpus = self.artifacts.corpus(snapshot_id)
            observed = {}
            for chunk in corpus.chunks.values():
                if chunk.evidence_id in evidence_ids:
                    record = corpus.records[chunk.knowledge_id]
                    if identity.role in record.allowed_roles and record.project_id in (projects | {None}):
                        observed[chunk.evidence_id] = chunk.knowledge_id
            if observed.keys() != evidence_ids or any(
                citation.evidence_id not in observed
                or corpus.records[observed[citation.evidence_id]].source_uri != citation.source_uri
                for citation in response.citations
            ):
                raise AccessDenied("turn evidence is unavailable")
            payload = {
                "query": request.model_dump(mode="json", exclude={"conversation_history", "user_context"}),
                "identity": {**identity.model_dump(mode="json"), "allowed_projects": sorted(identity.allowed_projects)},
                "response": {**response.model_dump(mode="json", exclude={"metadata"}),
                             "model_origins": sorted(response.model_origins)},
                "snapshot_id": snapshot_id, "projects": sorted(projects), "evidence": observed,
            }
            previous = db.optional("turn", response.trace_id)
            if previous and previous != payload:
                raise WriteConflict("trace already belongs to a different turn")
            db.put("turn", response.trace_id, payload)

    def _check_turn(self, turn, actor, project, evidence_ids, *, session):
        owner = UserContext.model_validate(turn["identity"])
        if (
            owner.user_id != actor.user_id or owner.role != actor.role
            or (session and owner.session_id != actor.session_id)
        ):
            raise RecordNotFound("turn is unavailable")
        self.artifacts.rules.authorize_projects(actor, frozenset(turn["projects"]))
        global_source = project is None and bool(evidence_ids)
        if project not in (set(turn["projects"]) or {None}) and not global_source:
            raise AccessDenied("feedback project is outside the turn")
        for evidence_id in evidence_ids:
            key = turn["evidence"].get(evidence_id)
            if key is None:
                raise AccessDenied("feedback evidence is unavailable")
            source = self.artifacts.get(key, snapshot_id=turn["snapshot_id"])
            if source.project_id not in (None, project) or actor.role not in source.allowed_roles:
                raise AccessDenied("feedback evidence is outside the scope")

    def _submit(self, db, feedback, actor, kind, evidence_ids, *, confirmation_id=None):
        turn = db.get("turn", feedback.original_trace_id)
        if feedback.original_query_id != turn["query"]["query_id"]:
            raise RecordNotFound("query is unavailable")
        evidence_ids = set(evidence_ids)
        if feedback.previous_knowledge_id:
            matches = {ev for ev, key in turn["evidence"].items() if key == feedback.previous_knowledge_id}
            if not matches:
                raise AccessDenied("feedback knowledge is unavailable")
            evidence_ids.update(matches)
        self._check_turn(turn, actor, feedback.project_id, evidence_ids, session=True)
        fields = feedback.model_dump(mode="json", include={
            "original_query_id", "original_trace_id", "project_id", "correction", "evidence_uris",
            "previous_knowledge_id",
        })
        key = digest([actor.user_id, fields, kind, sorted(evidence_ids), confirmation_id])
        existing = db.optional("feedback_key", key)
        if existing:
            return self._feedback(db, existing["id"])[0]
        timestamp = now()
        submitted = FeedbackRecord(
            feedback_id=uuid4().hex, submitted_by=actor.user_id, status=FeedbackStatus.SUBMITTED,
            created_at=timestamp, updated_at=timestamp, **fields,
        )
        self._save_feedback(db, submitted, {
            "kind": kind, "evidence_ids": sorted(evidence_ids), "confirmation_id": confirmation_id,
        })
        db.put("feedback_key", key, {"id": submitted.feedback_id})
        db.audit("submitted", actor, submitted.project_id, feedback_id=submitted.feedback_id)
        return submitted

    def submit(
        self, feedback: FeedbackRecord, *, actor: UserContext,
        kind: FeedbackKind = FeedbackKind.WRONG_ANSWER, evidence_ids=(),
    ) -> FeedbackRecord:
        if (
            feedback.submitted_by != actor.user_id or feedback.status != FeedbackStatus.SUBMITTED
            or any(getattr(feedback, field) is not None for field in (
                "owner_id", "reviewer_id", "reviewed_at", "review_note", "proposed_knowledge_id",
                "applied_knowledge_id", "applied_snapshot_id",
            ))
        ):
            raise AccessDenied("feedback contains server-owned fields")
        with self.store.transaction(write=True) as db:
            return self._submit(db, feedback, actor, FeedbackKind(kind), evidence_ids)

    def capture_confirmation(
        self, *, actor: UserContext, trace_id: str, project_id: str | None, kind: FeedbackKind,
        issue: str, evidence_ids=(), confirmation: PendingConfirmation | None = None,
    ) -> FeedbackRecord:
        """Accept adjudication issues from a trusted Runtime adapter."""
        kind = FeedbackKind(kind)
        if kind == FeedbackKind.WRONG_ANSWER:
            raise ValueError("an Agent confirmation requires a knowledge issue")
        with self.store.transaction(write=True) as db:
            turn = db.get("turn", trace_id)
            response = AgentResponse.model_validate(turn["response"])
            query_id = turn["query"]["query_id"]
            ids = set(evidence_ids)
            if confirmation is not None:
                if (
                    confirmation.trace_id != trace_id or confirmation.query_id != query_id
                    or confirmation.knowledge_snapshot_id != turn["snapshot_id"]
                    or confirmation.project_ids != frozenset(turn["projects"])
                    or confirmation.request_id != response.confirmation_request_id
                    or confirmation.as_of != TypeAdapter(Timestamp).validate_python(turn["query"]["as_of"])
                ):
                    raise AccessDenied("confirmation does not belong to the turn")
                ids.update(confirmation.conflicting_evidence_ids)
            self._check_turn(turn, actor, project_id, ids, session=True)
            if response.status not in {ResponseStatus.NEEDS_CONFIRMATION, ResponseStatus.INSUFFICIENT_EVIDENCE}:
                raise WriteConflict("turn did not request adjudication")
            versions = sorted({turn["evidence"][ev] for ev in ids})
            topic = versions or [turn["snapshot_id"], " ".join(turn["query"]["query"].split())]
            key = digest([actor.user_id, project_id, kind, topic])
            index = db.optional("confirmation_key", key)
            if index:
                prior, _ = self._feedback(db, index["id"])
                if prior.status in {FeedbackStatus.SUBMITTED, FeedbackStatus.IN_REVIEW, FeedbackStatus.APPROVED}:
                    occurrence = digest([prior.feedback_id, trace_id])
                    if trace_id != prior.original_trace_id and not db.optional("confirmation_occurrence", occurrence):
                        db.audit("confirmation_linked", actor, project_id, feedback_id=prior.feedback_id,
                                 trace_id=trace_id, evidence_ids=sorted(ids),
                                 confirmation_id=response.confirmation_request_id)
                        db.put("confirmation_occurrence", occurrence, {"trace_id": trace_id})
                    return prior
            timestamp = now()
            result = self._submit(db, FeedbackRecord(
                feedback_id=uuid4().hex, submitted_by=actor.user_id, original_query_id=query_id,
                original_trace_id=trace_id, project_id=project_id, correction=issue,
                status=FeedbackStatus.SUBMITTED, created_at=timestamp, updated_at=timestamp,
            ), actor, kind, ids, confirmation_id=response.confirmation_request_id)
            db.put("confirmation_key", key, {"id": result.feedback_id})
            return result

    @staticmethod
    def _feedback_record(raw):
        return FeedbackRecord.model_validate(raw["record"])

    @classmethod
    def _feedback(cls, db, key):
        raw = db.get("feedback", key)
        return cls._feedback_record(raw), raw

    @staticmethod
    def _save_feedback(db, record, raw):
        db.put("feedback", record.feedback_id, {**raw, "record": record.model_dump(mode="json")})

    def list_feedback(self, actor: UserContext) -> tuple[FeedbackRecord, ...]:
        with self.store.transaction() as db:
            result = []
            for raw in db.rows("feedback"):
                record = FeedbackRecord.model_validate(raw["record"])
                if record.submitted_by != actor.user_id:
                    continue
                turn = db.get("turn", record.original_trace_id)
                try:
                    self._check_turn(turn, actor, record.project_id, raw["evidence_ids"], session=False)
                except (AccessDenied, RecordNotFound):
                    continue
                result.append(record)
            return tuple(result)

    def feedback_detail(self, feedback_id: str, *, actor: UserContext):
        with self.store.transaction() as db:
            record, raw = self._feedback(db, feedback_id)
            turn = db.get("turn", record.original_trace_id)
            if record.submitted_by == actor.user_id:
                self._check_turn(turn, actor, record.project_id, raw["evidence_ids"], session=False)
            else:
                self._govern(actor, record.project_id)
                self.artifacts.rules.authorize_projects(actor, frozenset(turn["projects"]))
                for key in turn["evidence"].values():
                    if actor.role not in self.artifacts.get(key, snapshot_id=turn["snapshot_id"]).allowed_roles:
                        raise RecordNotFound("feedback sources are unavailable")
            return {
                **raw, "query": turn["query"], "original_response": turn["response"],
                "snapshot_id": turn["snapshot_id"], "session_id": turn["identity"]["session_id"],
                "knowledge_ids": sorted({turn["evidence"][ev] for ev in raw["evidence_ids"]}),
            }

    def list_confirmations(self, actor: UserContext):
        with self.store.transaction() as db:
            items = [(self._feedback_record(raw), raw) for raw in db.rows("feedback")
                     if raw.get("confirmation_id") or raw["kind"] in {
                         FeedbackKind.UNCLEAR_AUTHORITY, FeedbackKind.UNCLEAR_STATUS
                     }]
        for record, _ in items:
            try:
                yield self.feedback_detail(record.feedback_id, actor=actor)
            except (AccessDenied, RecordNotFound):
                continue
