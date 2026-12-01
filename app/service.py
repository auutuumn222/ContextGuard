"""Phase 3B adapter for the frozen WebApplicationService port."""

from contextvars import ContextVar
from dataclasses import dataclass, field
from contextlib import nullcontext
from datetime import UTC, datetime
from threading import Lock, RLock
from uuid import uuid4

from contextguard.application import BEIJING, _DATE
from contextguard.contracts import (
    AccessDenied, AgentResponse, BackendError, DemoIdentity, Evidence, FeedbackStatus,
    GovernanceService, QueryRequest, RecordNotFound, ResponseStatus, RetrievalRequest, TraceEvent,
    UserContext, WriteConflict,
)
from contextguard.knowledge.policy import is_effective
from contextguard.feedback.feedback import FeedbackKind


PRESETS = {
    "manager": "跨项目经理",
    "merchant": "商家运营",
    "creator": "达人运营",
    "growth": "用户增长运营",
    "maintainer": "知识负责人",
}

_CAPTURE: ContextVar[dict[str, Evidence] | None] = ContextVar("web_turn_evidence", default=None)
_GOVERNANCE_ROLE = "knowledge_maintainer"


class GovernanceUnavailable(BackendError):
    """No governance service was connected to this process."""


class ObservedRetriever:
    def __init__(self, retriever):
        self.retriever = retriever

    def retrieve(self, grant):
        result = self.retriever.retrieve(grant)
        captured = _CAPTURE.get()
        if captured is not None:
            for item in result.evidence:
                captured.setdefault(item.evidence_id, item)
        return result


@dataclass
class Answer:
    query: str
    query_id: str
    response: AgentResponse
    trace: tuple[TraceEvent, ...]
    metrics: dict
    evidence: dict[str, Evidence]
    conflicts: frozenset[str]
    projects: frozenset[str]
    snapshot_id: str


@dataclass
class Session:
    actor: UserContext
    snapshot_id: str
    owner: str
    lock: RLock = field(default_factory=RLock)
    answers: dict[str, Answer] = field(default_factory=dict)
    pending_at: datetime | None = None
    pending_query: tuple[str, str] | None = None
    closed: bool = False


class WebService:
    def __init__(self, application, reports, *, governance: GovernanceService | None = None,
                 governance_reader=None, release_plan=None, serialize_turns=False):
        self.application = application
        self.reports = reports
        self.governance = governance
        self.governance_reader = governance_reader
        self.release_plan = release_plan
        self.jobs: dict[str, str] = {}
        self.sessions = {}
        self.answer_sessions = {}
        self._lock = Lock()
        self._turn_gate = Lock() if serialize_turns else nullcontext()
        if release_plan is None:
            runtime = application.runtime
            runtime.retrievers = {name: ObservedRetriever(item) for name, item in runtime.retrievers.items()}

    @property
    def catalog_ids(self):
        return ((self.application.active_snapshot_id,) if self.release_plan else tuple(self.application.snapshots))

    def list_demo_identities(self):
        return tuple(DemoIdentity(preset_id=key, display_name=PRESETS[key]) for key in self.application.presets)

    def list_projects(self, actor):
        self.application.knowledge.policy.rules.authorize_projects(actor, actor.allowed_projects)
        return actor.allowed_projects

    def create_session(self, actor, *, project_id, snapshot_id):
        if project_id is not None and project_id not in self.list_projects(actor):
            raise AccessDenied()
        if self.release_plan:
            if snapshot_id != self.application.active_snapshot_id:
                raise WriteConflict("the serving snapshot changed")
        self.snapshot(actor, snapshot_id)
        session_id = uuid4().hex
        identity = actor.model_copy(update={"session_id": session_id, "current_project": project_id})
        with self._lock:
            self.sessions[session_id] = Session(identity, snapshot_id, actor.session_id)
        return session_id

    def session(self, actor, session_id):
        with self._lock:
            session = self.sessions.get(session_id)
        if (session is None or session.closed or session.owner != actor.session_id
                or session.actor.user_id != actor.user_id or session.actor.role != actor.role
                or session.actor.allowed_projects != actor.allowed_projects):
            raise RecordNotFound()
        return session

    def reset(self, actor, session_id):
        session = self.session(actor, session_id)
        with session.lock, self._lock:
            session.closed = True
            self.sessions.pop(session_id, None)
            for trace_id in session.answers:
                self.answer_sessions.pop(trace_id, None)
            if self.release_plan:
                self.application.forget(session.actor)

    def _turn(self, session, query, as_of, *, clarification=False):
        if session.closed:
            raise RecordNotFound()
        if clarification != (session.pending_at is not None):
            raise WriteConflict()
        dates = set(_DATE.findall(query))
        if not clarification and len(dates) == 1:
            as_of = datetime(*map(int, next(iter(dates))), hour=9, tzinfo=BEIJING)
        request = QueryRequest(query_id=uuid4().hex, query=query, user_context=session.actor, as_of=as_of)
        original = session.pending_query or (query, request.query_id)
        captured = {}
        token = _CAPTURE.set(captured)
        try:
            with self._turn_gate:
                if self.release_plan:
                    session.snapshot_id = self.application.active_snapshot_id
                    result = self.application.run(request, session.snapshot_id, wrap=ObservedRetriever)
                else:
                    result = self.application.run(request, session.snapshot_id)
        finally:
            _CAPTURE.reset(token)

        raw = result.response
        allowed_metadata = {"as_of", "model_calls", "reason", "resolved_project_ids", "tool_steps"}
        response = raw.model_copy(update={"metadata": {
            key: value for key, value in raw.metadata.items() if key in allowed_metadata
        }})
        scopes = frozenset(response.metadata.get("resolved_project_ids") or ())
        safe_status = response.status not in {ResponseStatus.ACCESS_DENIED, ResponseStatus.ERROR}
        candidates = self._grant(session.actor, session.snapshot_id, scopes, as_of) if safe_status else frozenset()
        observed = {eid for event in result.trace if event.event_type == "retrieval"
                    for eid in event.output_summary.evidence_ids}
        conflicts = frozenset(eid for event in result.trace if event.step_id.endswith(":evidence_assessed")
                              for eid in event.output_summary.evidence_ids)
        context = {eid for event in result.trace if event.step_id.endswith(":context_budget")
                   for eid in event.output_summary.evidence_ids}
        citation_ids = {cite.evidence_id for cite in response.citations}
        evidence = {key: item for key, item in captured.items() if key in observed
                    and item.knowledge_id in candidates and (
                        key in context or key in conflicts or item.eligibility == "pending_background"
                    )}
        if not citation_ids <= evidence.keys():
            response = response.model_copy(update={
                "status": ResponseStatus.ERROR, "answer": None, "citations": (),
                "clarification_question": None, "confirmation_request_id": None,
                "metadata": {"reason": "evidence_unavailable"},
            })
            evidence = {}

        visible_ids = {key for key, item in captured.items() if key in observed and item.knowledge_id in candidates}
        trace = tuple(event.model_copy(update={
            field: summary.model_copy(update={"evidence_ids": tuple(
                key for key in summary.evidence_ids if key in visible_ids
            )}) for field, summary in (
                ("input_summary", event.input_summary), ("output_summary", event.output_summary)
            )
        }) for event in result.trace)
        metrics = {
            "snapshot_id": session.snapshot_id,
            "latency_ms": result.latency_ms,
            "model_calls": result.model_calls if trace else None,
            "retrieval_ms": result.retrieval_ms if any(
                e.event_type == "retrieval" and e.duration_ms is not None for e in trace
            ) else None,
            "usage": result.usage,
            "missing_usage_calls": result.missing_usage_calls if trace else None,
            "citations": len(response.citations),
            "http_status": next((e.metadata.http_status for e in trace if e.metadata.http_status in {402, 429}), None),
        }
        if raw.status not in {ResponseStatus.ERROR, ResponseStatus.ACCESS_DENIED}:
            session.pending_at = as_of if raw.status == ResponseStatus.NEEDS_CLARIFICATION else None
            session.pending_query = original if session.pending_at is not None else None
        if self.release_plan and response.status not in {
            ResponseStatus.ERROR, ResponseStatus.ACCESS_DENIED, ResponseStatus.NEEDS_CLARIFICATION
        }:
            receipt = request.model_copy(update={"query": original[0], "as_of": as_of})
            self.governance.register_turn(receipt, response, snapshot_id=session.snapshot_id,
                                          evidence_ids=frozenset(evidence))
            if len(scopes) <= 1:
                project = next(iter(scopes), None)
                relevant = {key for key, ev in evidence.items() if ev.project_id in (project, None)}
                pending = {key for key in relevant if evidence[key].eligibility == "pending_background"}
                kind, issue, ids = None, None, ()
                if response.status == ResponseStatus.NEEDS_CONFIRMATION:
                    kind = FeedbackKind.CONFLICT
                    issue, ids = "请负责人核对相互冲突的正式规则及来源权威性。", conflicts & relevant
                elif response.status == ResponseStatus.INSUFFICIENT_EVIDENCE and pending:
                    kind = FeedbackKind.UNCLEAR_STATUS
                    issue, ids = "当前规则和待确认变化需要负责人核对。", pending
                if kind and ids:
                    saved = self.governance.capture_confirmation(
                        actor=session.actor, trace_id=response.trace_id, project_id=project,
                        kind=kind, issue=issue, evidence_ids=ids,
                    )
                    response.metadata["confirmation_feedback_id"] = saved.feedback_id
        answer = Answer(original[0], request.query_id if self.release_plan else original[1],
                        response, trace, metrics, evidence, frozenset(conflicts & evidence.keys()), scopes,
                        session.snapshot_id)
        session.answers[response.trace_id] = answer
        with self._lock:
            self.answer_sessions[response.trace_id] = session.actor.session_id
        return response

    def submit_question(self, actor, *, session_id, query, as_of):
        session = self.session(actor, session_id)
        with session.lock:
            return self._turn(session, query, as_of)

    def reply_to_clarification(self, actor, *, session_id, reply):
        session = self.session(actor, session_id)
        with session.lock:
            return self._turn(session, reply, session.pending_at, clarification=True)

    def answer(self, actor, session_id, trace_id):
        session = self.session(actor, session_id)
        self.snapshot(actor, session.snapshot_id)
        with session.lock:
            answer = session.answers.get(trace_id)
            if session.closed or answer is None or not answer.projects <= self.list_projects(actor):
                raise RecordNotFound()
            return answer

    def get_answer(self, actor, *, session_id, trace_id):
        return self.answer(actor, session_id, trace_id).response

    def get_trace(self, actor, *, session_id, trace_id):
        return self.answer(actor, session_id, trace_id).trace

    def get_evidence(self, actor, *, session_id, trace_id, evidence_id):
        session = self.session(actor, session_id)
        answer = self.answer(actor, session_id, trace_id)
        item = answer.evidence.get(evidence_id)
        if item is None:
            raise RecordNotFound()
        self.knowledge_record(actor, answer.snapshot_id, item.knowledge_id)
        return item

    def snapshot(self, actor, snapshot_id):
        self.list_projects(actor)
        if self.release_plan:
            return self.application.served(snapshot_id)
        try:
            return self.application.snapshots[snapshot_id]
        except KeyError:
            raise RecordNotFound() from None

    def _grant(self, actor, snapshot_id, projects, as_of):
        self.snapshot(actor, snapshot_id)
        return self.application.knowledge.policy.authorize(
            RetrievalRequest(query="knowledge catalog", project_ids=projects, user_context=actor,
                             as_of=as_of, top_k=1, include_history=True, include_pending=True),
            request_id=uuid4().hex, snapshot_id=snapshot_id,
        ).candidate_knowledge_ids

    def list_knowledge(self, actor, *, snapshot_id, project_id):
        projects = self.list_projects(actor) if project_id is None else frozenset({project_id})
        ids = self._grant(actor, snapshot_id, projects, datetime.now(UTC))
        if self.release_plan:
            return tuple(item for item in self.application.knowledge.list_records(snapshot_id=snapshot_id)
                         if item.knowledge_id in ids)
        return tuple(item for key, item in self.snapshot(actor, snapshot_id).corpus.records.items() if key in ids)

    def knowledge_record(self, actor, snapshot_id, knowledge_id):
        for item in self.list_knowledge(actor, snapshot_id=snapshot_id, project_id=None):
            if item.knowledge_id == knowledge_id:
                return item
        raise RecordNotFound()

    def get_version_history(self, actor, *, snapshot_id, knowledge_id):
        visible = {item.knowledge_id for item in self.list_knowledge(actor, snapshot_id=snapshot_id, project_id=None)}
        if knowledge_id not in visible:
            raise RecordNotFound()
        repository = (self.application.knowledge._repository(snapshot_id) if self.release_plan
                      else self.application.knowledge.repository)
        rows = repository.version_history(knowledge_id, snapshot_id=snapshot_id)
        return tuple(item for item in rows if item.knowledge_id in visible)

    def snapshot_info(self, actor, snapshot_id, *, as_of, project_id=None):
        if self.release_plan:
            with self.application.open_snapshot(snapshot_id) as resources:
                return self._snapshot_info(actor, snapshot_id, resources, as_of, project_id)
        resources = self.snapshot(actor, snapshot_id)
        return self._snapshot_info(actor, snapshot_id, resources, as_of, project_id)

    def _snapshot_info(self, actor, snapshot_id, resources, as_of, project_id):
        rows = self.list_knowledge(actor, snapshot_id=snapshot_id, project_id=project_id)
        ids = {item.knowledge_id for item in rows}
        content_id = resources.corpus.content_id
        return {
            "id": snapshot_id,
            "dense": resources.dense.info(snapshot_id, content_id=content_id).index_version,
            "sparse": resources.sparse.version(snapshot_id, content_id=content_id),
            "documents": len({item.source_uri for item in rows}),
            "records": len(rows),
            "projects": len({item.project_id for item in rows if item.project_id is not None}),
            "chunks": sum(item.knowledge_id in ids for item in resources.corpus.chunks.values()),
            "active": sum(item.status in {"active", "superseded"} and is_effective(item, as_of) for item in rows),
            "history": sum(item.status == "superseded" for item in rows),
            "pending": sum(item.status == "pending" for item in rows),
        }

    def governance_service(self, actor, *, review=False):
        self.list_projects(actor)
        if review and actor.role != _GOVERNANCE_ROLE:
            raise AccessDenied()
        if self.governance is None:
            raise GovernanceUnavailable()
        return self.governance

    def submit_feedback(self, actor, feedback):
        if feedback.submitted_by != actor.user_id or feedback.status != FeedbackStatus.SUBMITTED:
            raise AccessDenied()
        if feedback.project_id is not None and feedback.project_id not in self.list_projects(actor):
            raise AccessDenied()
        with self._lock:
            session_id = self.answer_sessions.get(feedback.original_trace_id)
        answer = self.answer(actor, session_id, feedback.original_trace_id)
        if answer.query_id != feedback.original_query_id:
            raise RecordNotFound()
        if ((feedback.project_id is None and answer.projects) or
                (feedback.project_id is not None and feedback.project_id not in answer.projects) or
                not set(feedback.evidence_uris) <= {item.source_uri for item in answer.evidence.values()}):
            raise AccessDenied()
        return self.governance_service(actor).submit(feedback, actor=actor)

    def submit_real_feedback(self, actor, session, answer, record, evidence_ids, category, material_id):
        kind = {"知识过期": FeedbackKind.OUTDATED, "证据不足": FeedbackKind.MISSING}.get(
            category, FeedbackKind.WRONG_ANSWER,
        )
        if material_id:
            material = self.release_plan.material(actor)
            if material_id != material["id"] or record.project_id != self.release_plan.old.project_id:
                raise AccessDenied()
            if not any(answer.evidence[key].knowledge_id == self.release_plan.old.knowledge_id
                       for key in evidence_ids):
                raise WriteConflict("support material requires the related earlier cited version")
            record = record.model_copy(update={
                "evidence_uris": (*record.evidence_uris, material["source_uri"]),
                "previous_knowledge_id": self.release_plan.old.knowledge_id,
            })
        return self.governance.submit(record, actor=session.actor, kind=kind, evidence_ids=evidence_ids)

    def real_queue(self, actor):
        governance = self.governance_service(actor, review=True)
        feedback = []
        for item in governance.list_pending_feedback(actor):
            try:
                detail = governance.feedback_detail(item["feedback_id"], actor=actor)
            except (AccessDenied, RecordNotFound):
                continue
            feedback.append({
                "record": detail["record"], "question": detail["query"]["query"],
                "answer": detail["original_response"]["answer"], "snapshot": detail["snapshot_id"],
                "original_rules": [self.knowledge_record(actor, detail["snapshot_id"], key).model_dump(
                    mode="json", exclude={"allowed_roles", "authority_level"}
                ) for key in detail["knowledge_ids"]],
                "evidence_ids": detail["evidence_ids"],
            })
        confirmations = [{
            "id": item["confirmation_id"] or item["record"]["feedback_id"],
            "feedback_id": item["record"]["feedback_id"], "recorded_at": item["record"]["created_at"],
            "question": item["query"]["query"], "answer": item["original_response"]["answer"],
            "trace_id": item["record"]["original_trace_id"], "snapshot": item["snapshot_id"],
            "status": item["record"]["status"], "reason": item["record"]["correction"],
            "evidence_ids": item["evidence_ids"], "evidence": [],
        } for item in governance.list_confirmations(actor)]
        with self._lock:
            jobs = dict(self.jobs)
        changes, publications = self.list_pending_changes(actor), self.list_publications(actor)
        visible = {item.change_id for item in (*changes, *publications)}
        return {"feedback": feedback, "confirmations": confirmations, "changes": changes,
                "publications": publications, "audit": governance.audit_history(actor),
                "jobs": {key: jobs[key] for key in visible & jobs.keys()}}

    def change_action(self, actor, change_id, action, *, reason=None, expected_snapshot_id=None):
        if not self.release_plan:
            raise GovernanceUnavailable()
        governance = self.governance_service(actor, review=True)
        change = governance.get_change(change_id, actor=actor)
        with self._lock:
            if change_id in self.jobs:
                raise WriteConflict("operation already in progress")
            self.jobs[change_id] = action
        try:
            if action == "review_approve" or action == "review_reject":
                return governance.review_change(change_id, actor=actor, approved=action == "review_approve",
                                                at=datetime.now(UTC), note=reason)
            if action == "prepare":
                governance.release.prepare(actor=actor, change=change)
                return governance.get_change(change_id, actor=actor)
            if action == "validate":
                with self._turn_gate:
                    return governance.validate_change(change_id, actor=actor)
            if action == "reopen":
                return governance.reopen_failed(change_id, actor=actor, reason=reason or "")
            if not expected_snapshot_id or not reason:
                raise ValueError("publish and rollback require explicit snapshot and reason")
            if action == "publish":
                if expected_snapshot_id != change.base_snapshot_id:
                    raise WriteConflict("publication base has changed")
                return governance.release.activate(actor=actor, change=change, reason=reason)
            if action == "rollback":
                return governance.release.rollback(actor=actor, change_id=change_id,
                                                   expected_snapshot_id=expected_snapshot_id, reason=reason)
            raise ValueError("unknown change operation")
        finally:
            with self._lock:
                self.jobs.pop(change_id, None)

    def list_pending_changes(self, actor):
        self.governance_service(actor, review=True)
        if self.release_plan:
            return self.governance.list_pending_changes(actor)
        if self.governance_reader is None:
            raise GovernanceUnavailable()
        return self.governance_reader.pending(actor)

    def list_publications(self, actor):
        self.governance_service(actor, review=True)
        if self.release_plan:
            return self.governance.list_publications(actor)
        if self.governance_reader is None:
            raise GovernanceUnavailable()
        return self.governance_reader.publications(actor)

    def get_regression_result(self, actor, *, report_id):
        self.governance_service(actor, review=True)
        if self.release_plan:
            return self.governance.get_regression_result(actor, report_id=report_id)
        if self.governance_reader is None:
            raise GovernanceUnavailable()
        return self.governance_reader.regression(actor, report_id)

    def confirmations(self, actor):
        self.governance_service(actor, review=True)
        with self._lock:
            sessions = tuple(self.sessions.values())
        confirmations = []
        for session in sessions:
            with session.lock:
                answers = tuple(session.answers.values()) if not session.closed else ()
            visible = {record.knowledge_id for record in self.list_knowledge(
                actor, snapshot_id=session.snapshot_id, project_id=None,
            )}
            for answer in answers:
                if (answer.response.status != ResponseStatus.NEEDS_CONFIRMATION
                        or not answer.projects <= actor.allowed_projects
                        or not {item.knowledge_id for item in answer.evidence.values()} <= visible):
                    continue
                confirmations.append({
                    "id": answer.response.confirmation_request_id, "question": answer.query,
                    "answer": answer.response.answer, "snapshot": session.snapshot_id,
                    "recorded_at": answer.trace[-1].timestamp if answer.trace else None,
                    "evidence": [item for key, item in answer.evidence.items() if key in answer.conflicts],
                })
        return confirmations

    def get_evaluation_report(self, actor, *, report_id):
        projects = self.list_projects(actor)
        report = self.reports.get(report_id)
        failures = []
        for row in report.pop("failures"):
            snapshot_id = row.pop("snapshot")
            report_projects = row.pop("projects")
            role = row.pop("role")
            ids = set(row.pop("knowledge_ids"))
            visible = report_projects is not None and set(report_projects) <= projects
            if visible and snapshot_id in self.catalog_ids:
                allowed = {record.knowledge_id for record in self.list_knowledge(
                    actor, snapshot_id=snapshot_id, project_id=None,
                )}
                visible = ids <= allowed and (actor.role == role or actor.role == _GOVERNANCE_ROLE)
            else:
                visible = False
            if not visible:
                row.update(question=None, answer=None)
            failures.append(row)
        return {**report, "failures": failures}
