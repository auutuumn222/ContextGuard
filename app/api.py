"""Loopback FastAPI transport for the ContextGuard demo."""

from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.responses import JSONResponse
from pydantic import Field, StringConstraints

from contextguard.contracts import (
    AccessDenied, BackendError, FeedbackRecord, FeedbackStatus, RecordNotFound,
    ResponseStatus, UserContext, WriteConflict,
)
from contextguard.contracts.common import ContractModel, Timestamp

from .governance import ReviewContext
from .service import GovernanceUnavailable
from .startup import open_service


Identifier = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$")]
Question = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
Category = Literal["回答正确", "回答有误", "知识过期", "证据不足", "提交纠错"]


class IdentityInput(ContractModel):
    preset_id: Identifier


class SessionInput(ContractModel):
    project_id: Identifier | None = None
    snapshot_id: Identifier


class ChatInput(ContractModel):
    query: Question
    as_of: Timestamp


class ReplyInput(ContractModel):
    reply: Question


class FeedbackInput(ContractModel):
    trace_id: Identifier
    category: Category
    correction: Question | None = None
    evidence_ids: tuple[Identifier, ...] = Field(default=(), max_length=20)
    material_id: Identifier | None = None


class ReviewInput(ContractModel):
    approved: bool
    expected_updated_at: Timestamp
    note: Question


class ProposeInput(ContractModel):
    material_id: Identifier
    expected_snapshot_id: Identifier


class ChangeInput(ContractModel):
    reason: Question | None = None
    expected_snapshot_id: Identifier | None = None


_ERRORS = {
    GovernanceUnavailable: (503, "governance_unavailable", "治理服务尚未接入。"),
    AccessDenied: (403, "access_denied", "当前模拟身份没有此操作权限。"),
    RecordNotFound: (404, "not_found", "资源不可用或超出当前访问范围。"),
    WriteConflict: (409, "state_conflict", "会话或记录状态已变化，请刷新后重试。"),
    BackendError: (503, "backend_unavailable", "服务暂时不可用。"),
    RequestValidationError: (422, "invalid_input", "输入格式无效，请检查字段和时区。"),
    ValueError: (422, "invalid_input", "输入值无效，请检查会话与查询时点。"),
    Exception: (500, "internal_error", "服务处理失败。"),
}


def handle_error(_, exc):
    status, code, message = next(value for cls, value in _ERRORS.items() if isinstance(exc, cls))
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=status)


def visible_error(status, code, message):
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=status)


def public_record(record, visible_ids=None, *, detail=False):
    excluded = {"allowed_roles", "authority_level"}
    if not detail:
        excluded.add("content")
    payload = record.model_dump(mode="json", exclude=excluded)
    if visible_ids is not None and payload["supersedes"] not in visible_ids:
        payload["supersedes"] = None
    return payload


def actor_for(request: Request, credentials: Annotated[HTTPAuthorizationCredentials | None,
                                                       Depends(HTTPBearer(auto_error=False))]):
    actor = request.app.state.identities.get(credentials.credentials) if credentials else None
    if actor is None:
        from fastapi import HTTPException
        raise HTTPException(401, detail="请选择模拟身份。")
    return actor


Actor = Annotated[UserContext, Depends(actor_for)]


def create_api(lifespan_factory=open_service):
    from contextlib import asynccontextmanager
    from secrets import token_urlsafe

    @asynccontextmanager
    async def lifespan(api):
        # The application is opened once per Uvicorn process.
        with lifespan_factory() as service:
            api.state.service = service
            api.state.identities = {}
            yield

    api = FastAPI(
        title="ContextGuard Web Demo", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None,
        exception_handlers=dict.fromkeys(_ERRORS, handle_error),
    )

    @api.middleware("http")
    async def local_only(request, call_next):
        if request.url.hostname not in {"127.0.0.1", "localhost", "::1", "testserver"}:
            return visible_error(403, "local_only", "Demo 服务仅供本机访问。")
        if request.headers.get("origin"):
            return visible_error(403, "browser_origin", "请从本地工作台访问。")
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    def web(request: Request):
        return request.app.state.service

    Service = Annotated[object, Depends(web)]

    @api.get("/health")
    def health(service: Service):
        return {
            "status": "ready", "mode": service.mode, "governance": service.governance_mode,
            "model": "Fake LLM · ExtractiveDemoModel" if service.mode == "offline" else "ModelScope · Qwen/Qwen3.5-35B-A3B",
            "quota": service.quota.info() if service.quota is not None else None,
            "active_snapshot_id": service.catalog_ids[0] if service.release_plan else None,
        }

    @api.get("/identities")
    def identities(service: Service):
        return service.list_demo_identities()

    @api.post("/identities")
    def select_identity(body: IdentityInput, request: Request, service: Service):
        if body.preset_id not in {p.preset_id for p in service.list_demo_identities()}:
            raise AccessDenied()
        actor = service.application.demo_identity(body.preset_id, None)
        token = token_urlsafe(32)
        request.app.state.identities[token] = actor
        return {"token": token, "role": actor.role, "projects": sorted(service.list_projects(actor))}

    @api.get("/projects")
    def projects(actor: Actor, service: Service):
        return sorted(service.list_projects(actor))

    @api.get("/snapshots")
    def snapshots(actor: Actor, service: Service, as_of: Timestamp, project_id: Identifier | None = None):
        return [service.snapshot_info(actor, sid, as_of=as_of, project_id=project_id)
                for sid in service.catalog_ids]

    @api.post("/sessions", status_code=201)
    def create_session(body: SessionInput, actor: Actor, service: Service):
        return {"id": service.create_session(actor, **body.model_dump())}

    @api.delete("/sessions/{session_id}", status_code=204)
    def reset_session(session_id: Identifier, actor: Actor, service: Service):
        service.reset(actor, session_id)

    def turn_result(service, actor, session_id, response):
        answer = service.answer(actor, session_id, response.trace_id)
        citations = {item.evidence_id for item in response.citations}
        ids = sorted(answer.evidence, key=lambda key: (key not in citations, key not in answer.conflicts))
        return {"response": response, "metrics": answer.metrics, "evidence": [
            {"id": key, "eligibility": answer.evidence[key].eligibility,
             "cited": key in citations, "conflict": key in answer.conflicts}
            for key in ids
        ]}

    @api.post("/sessions/{session_id}/chat")
    def chat(session_id: Identifier, body: ChatInput, actor: Actor, service: Service):
        response = service.submit_question(actor, session_id=session_id, **body.model_dump())
        return turn_result(service, actor, session_id, response)

    @api.post("/sessions/{session_id}/clarification")
    def clarify(session_id: Identifier, body: ReplyInput, actor: Actor, service: Service):
        response = service.reply_to_clarification(actor, session_id=session_id, reply=body.reply)
        return turn_result(service, actor, session_id, response)

    @api.get("/sessions/{session_id}/answers/{trace_id}")
    def read_answer(session_id: Identifier, trace_id: Identifier, actor: Actor, service: Service):
        response = service.get_answer(actor, session_id=session_id, trace_id=trace_id)
        return turn_result(service, actor, session_id, response)

    @api.get("/sessions/{session_id}/answers/{trace_id}/trace")
    def trace(session_id: Identifier, trace_id: Identifier, actor: Actor, service: Service):
        return service.get_trace(actor, session_id=session_id, trace_id=trace_id)

    @api.get("/sessions/{session_id}/answers/{trace_id}/evidence/{evidence_id}")
    def evidence(session_id: Identifier, trace_id: Identifier, evidence_id: Identifier, actor: Actor, service: Service):
        session = service.session(actor, session_id)
        item = service.get_evidence(actor, session_id=session_id, trace_id=trace_id, evidence_id=evidence_id)
        answer = service.answer(actor, session_id, trace_id)
        record = service.knowledge_record(actor, answer.snapshot_id, item.knowledge_id)
        return {
            **item.model_dump(mode="json"), "title": record.title,
            "effective_from": record.effective_from, "effective_to": record.effective_to,
            "verified": any(cite.evidence_id == evidence_id for cite in answer.response.citations),
            "conflict": evidence_id in answer.conflicts,
        }

    @api.get("/knowledge/{snapshot_id}")
    def knowledge(snapshot_id: Identifier, actor: Actor, service: Service, project_id: Identifier | None = None,
                  keyword: Annotated[str, StringConstraints(max_length=160)] = ""):
        rows = service.list_knowledge(actor, snapshot_id=snapshot_id, project_id=project_id)
        ids = {item.knowledge_id for item in rows}
        term = keyword.strip().casefold()
        return [public_record(item, ids) for item in rows if
                term in " ".join((item.title, item.topic, item.source_uri, item.content)).casefold()]

    @api.get("/knowledge/{snapshot_id}/{knowledge_id}/history")
    def history(snapshot_id: Identifier, knowledge_id: Identifier, actor: Actor, service: Service):
        rows = service.get_version_history(actor, snapshot_id=snapshot_id, knowledge_id=knowledge_id)
        ids = {item.knowledge_id for item in rows}
        return [public_record(item, ids, detail=True) for item in rows]

    @api.get("/knowledge/{snapshot_id}/{knowledge_id}/chunks")
    def chunks(snapshot_id: Identifier, knowledge_id: Identifier, actor: Actor, service: Service):
        service.knowledge_record(actor, snapshot_id, knowledge_id)
        return service.application.knowledge.repository.list_chunks(knowledge_id, snapshot_id=snapshot_id)

    @api.post("/sessions/{session_id}/feedback", status_code=201)
    def submit_feedback(session_id: Identifier, body: FeedbackInput, actor: Actor, service: Service):
        from uuid import uuid4

        service.governance_service(actor)
        if body.category != "回答正确" and body.correction is None:
            raise ValueError()
        session = service.session(actor, session_id)
        with session.lock:
            answer = service.answer(actor, session_id, body.trace_id)
            if answer.response.status in {ResponseStatus.ERROR, ResponseStatus.ACCESS_DENIED,
                                          ResponseStatus.NEEDS_CLARIFICATION}:
                raise WriteConflict()
            if len(answer.projects) > 1:
                raise WriteConflict()
            sources = [
                service.get_evidence(actor, session_id=session_id, trace_id=body.trace_id, evidence_id=key)
                for key in body.evidence_ids
            ]
            now = datetime.now(UTC)
            record = FeedbackRecord(
                feedback_id=uuid4().hex, submitted_by=actor.user_id, original_query_id=answer.query_id,
                original_trace_id=body.trace_id, project_id=next(iter(answer.projects), None),
                correction=f"【{body.category}】" + (body.correction or ""),
                evidence_uris=tuple(dict.fromkeys(source.source_uri for source in sources)),
                status=FeedbackStatus.SUBMITTED, created_at=now, updated_at=now,
            )
            if service.release_plan:
                return service.submit_real_feedback(
                    actor, session, answer, record, body.evidence_ids, body.category, body.material_id,
                )
            if body.material_id:
                raise ValueError()
            visible_evidence = tuple(answer.evidence.values())
            snapshot = session.snapshot_id
            knowledge_ids = tuple(dict.fromkeys(item.knowledge_id for item in visible_evidence))
            rules = tuple(service.knowledge_record(actor, snapshot, key) for key in knowledge_ids)
            context = ReviewContext(
                actor.session_id, answer.query, answer.response.answer, snapshot, knowledge_ids,
                tuple(body.evidence_ids), tuple(public_record(
                    rule, set(knowledge_ids), detail=True
                ) for rule in rules if rule.knowledge_id in {source.knowledge_id for source in sources}),
            )
            # The extension is used by the explicit local test reader. Governance writes still use the frozen port.
            reader = service.governance_reader
            if reader is None:
                return service.submit_feedback(actor, record)
            reader_lock = reader.lock if service.governance_mode == "fake" else session.lock
            with reader_lock:
                saved = service.submit_feedback(actor, record)
                reader.attach(saved.feedback_id, context)
            return saved

    @api.get("/feedback/mine")
    def own_feedback(actor: Actor, service: Service):
        service.governance_service(actor)
        if service.release_plan:
            return service.governance.list_feedback(actor)
        if service.governance_reader is None:
            raise GovernanceUnavailable()
        return service.governance_reader.own(actor)

    def review_visible(service, actor, context):
        allowed = {row.knowledge_id for row in service.list_knowledge(
            actor, snapshot_id=context.snapshot, project_id=None
        )}
        return set(context.knowledge_ids) <= allowed

    @api.get("/approvals")
    def approvals(actor: Actor, service: Service):
        service.governance_service(actor, review=True)
        if service.release_plan:
            return service.real_queue(actor)
        if service.governance_reader is None:
            raise GovernanceUnavailable()
        confirmations = service.confirmations(actor)
        return {"confirmations": confirmations, "feedback": [
            {"record": record, "question": context.question, "answer": context.answer,
             "snapshot": context.snapshot, "original_rules": context.original_rules,
             "evidence_ids": context.evidence_ids}
            for record, context in service.governance_reader.queue(actor) if review_visible(service, actor, context)
        ], "changes": service.list_pending_changes(actor), "publications": service.list_publications(actor)}

    @api.post("/approvals/{feedback_id}")
    def review(feedback_id: Identifier, body: ReviewInput, actor: Actor, service: Service):
        governance = service.governance_service(actor, review=True)
        if service.release_plan:
            return governance.review(feedback_id, actor=actor, reviewed_at=datetime.now(UTC), **body.model_dump())
        if service.governance_reader is None:
            raise GovernanceUnavailable()
        context = service.governance_reader.review_context(feedback_id, actor)
        if not review_visible(service, actor, context):
            raise RecordNotFound()
        return governance.review(
            feedback_id, actor=actor, reviewed_at=datetime.now(UTC), **body.model_dump(),
        )

    @api.get("/regression/{report_id}")
    def regression(report_id: Identifier, actor: Actor, service: Service):
        return service.get_regression_result(actor, report_id=report_id)

    @api.get("/feedback/support-material")
    def support_material(actor: Actor, service: Service):
        if not service.release_plan:
            raise GovernanceUnavailable()
        return service.release_plan.material(actor)

    @api.post("/feedback/{feedback_id}/proposal", status_code=201)
    def propose(feedback_id: Identifier, body: ProposeInput, actor: Actor, service: Service):
        governance = service.governance_service(actor, review=True)
        if not service.release_plan:
            raise GovernanceUnavailable()
        detail = governance.feedback_detail(feedback_id, actor=actor)
        versions = service.release_plan.proposal(actor, detail, body.material_id)
        return governance.propose(feedback_id, actor=actor, expected_snapshot_id=body.expected_snapshot_id,
                                  proposed_versions=versions)

    @api.get("/feedback/details/{feedback_id}")
    def feedback_detail(feedback_id: Identifier, actor: Actor, service: Service):
        if not service.release_plan:
            raise GovernanceUnavailable()
        detail = service.governance_service(actor).feedback_detail(feedback_id, actor=actor)
        return {key: value for key, value in detail.items() if key != "session_id"}

    @api.post("/changes/{change_id}/{action}")
    def change(change_id: Identifier, action: Literal[
        "review_approve", "review_reject", "prepare", "validate", "publish", "rollback", "reopen"
    ], body: ChangeInput, actor: Actor, service: Service):
        return service.change_action(actor, change_id, action, **body.model_dump())

    @api.get("/evaluation")
    def evaluation(actor: Actor, service: Service):
        service.list_projects(actor)
        reports = service.reports.catalog()
        kinds = set()
        for report_id in reports:
            try:
                kinds.add(service.reports.get(report_id)["kind"])
            except (BackendError, RecordNotFound):
                continue
        return {"reports": reports, "report_kinds": sorted(kinds), "dataset": service.reports.dataset()}

    @api.get("/evaluation/{report_id}")
    def evaluation_report(report_id: Identifier, actor: Actor, service: Service):
        report = service.get_evaluation_report(actor, report_id=report_id)
        return report

    return api


app = create_api()
