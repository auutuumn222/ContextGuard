"""One bounded execution of the agent state machine."""

import json
from contextvars import ContextVar
from datetime import UTC, datetime
from time import monotonic, perf_counter
from typing import TYPE_CHECKING
from uuid import uuid4

from contextguard.contracts import (
    AccessDenied, ActionDecision, AgentAction, AgentResponse, AgentState, AgentStatus, BackendError,
    ChatMessage, ClarificationState, ContextPackage, ContextTokenBudget, ConversationTurn, Evidence, EvidenceConflict,
    EvidenceAssessment, EvidenceEligibility, LLMRequest, LLMResponse, ModelError, ModelErrorCode,
    QueryRequest, ResponseStatus, RetrievalRequest, ToolCall, ToolErrorCode, ToolResult, TraceErrorCode,
    TraceEventType, VerificationStatus,
)
from contextguard.harness.session import PendingConfirmation, PendingTask, RuntimeSessionState
from contextguard.models.structured import parse_model_json
from contextguard.tools import ActionAuthorizer, BoundToolExecutor

from .limits import BudgetExceeded, DependencyTimeout, estimate_request
from .observe import TurnTrace
from .planning import AnswerDraft, StructuredRuntimePlanner, _PLANNER_SYSTEM, answer_request
from .routing import Route

if TYPE_CHECKING:
    from .runtime import KnowledgeAgentRuntime

A = AgentAction
S = ResponseStatus
E = TraceEventType
ACTIVE_TURN: ContextVar["Turn | None"] = ContextVar("contextguard_turn", default=None)
_AUTOMATIC = {A.ASSESS_EVIDENCE, A.ASK_CLARIFICATION, A.GENERATE_ANSWER, A.FINISH, A.REQUEST_CONFIRMATION}
_RULES = {
    "current": {EvidenceEligibility.CURRENT_RULE},
    "history": {EvidenceEligibility.HISTORICAL_RULE, EvidenceEligibility.HISTORICAL_BACKGROUND},
    "pending": {EvidenceEligibility.CURRENT_RULE, EvidenceEligibility.PENDING_BACKGROUND},
}
_RETRIEVALS = {A.SEARCH_KNOWLEDGE, A.GET_VERSION_HISTORY, A.RETRIEVE_ADDITIONAL_EVIDENCE}
_TOOL_ERRORS = {
    ToolErrorCode.ACCESS_DENIED: TraceErrorCode.ACCESS_DENIED,
    ToolErrorCode.BACKEND: TraceErrorCode.BACKEND,
    ToolErrorCode.NOT_FOUND: TraceErrorCode.NOT_FOUND,
    ToolErrorCode.TIMEOUT: TraceErrorCode.BACKEND,
    ToolErrorCode.INVALID_ARGUMENTS: TraceErrorCode.INVALID_INPUT,
}


class RepeatedAction(Exception):
    pass


class Turn:
    def __init__(self, runtime: "KnowledgeAgentRuntime", request: QueryRequest, trace: TurnTrace) -> None:
        self.runtime = runtime
        self.config = runtime.config
        self.original = request
        self.trace = trace
        self.started = perf_counter()
        self.deadline = monotonic() + self.config.session_timeout_seconds
        self.token_used = 0
        self.model_calls = 0
        self.action_errors = 0
        self.additional = 0
        self.retrieved = False
        self.origins = set()
        self.seen_retrievals: set[tuple[str, str, str]] = set()
        self.route: Route | None = None
        self.assessment: EvidenceAssessment | None = None
        self.verified: AgentResponse | None = None
        self.answer_attempts = 0
        self.repair: str | None = None
        self.model_feedback: str | None = None
        self.confirmation: PendingConfirmation | None = None
        self.state: AgentState | None = None
        self.action_deadline: float | None = None
        self.json_disabled = False

    def elapsed(self) -> float:
        return (perf_counter() - self.started) * 1000

    def check_deadline(self) -> None:
        if monotonic() >= self.deadline:
            raise BudgetExceeded("session_timeout")

    def call(self, function):
        timeout = self.config.tool_timeout_seconds
        if self.action_deadline is not None:
            timeout = self.action_deadline - monotonic()
            if timeout <= 0:
                self.check_deadline()
                raise DependencyTimeout("tool deadline exceeded")
        return self.runtime.pool.call(function, deadline=self.deadline, timeout=timeout)

    def run(self, session: RuntimeSessionState) -> AgentResponse:
        self.session = session
        self.pending = session.pending_task if session.clarification is not None else None
        if self.runtime.router.switching(self.original.query):
            self.pending = None
        # Resolve direct scope violations before sending any user text to a provider.
        self.runtime.router.resolve(self.original.query, session, self.pending)
        query = self.original.query
        if self.pending is not None:
            query = f"{self.pending.query}\n补充说明：{query}"
        self.state = AgentState(
            request=QueryRequest(
                query_id=self.original.query_id, user_context=session.identity, query=query,
                as_of=self.pending.as_of if self.pending is not None else self.original.as_of,
            ),
            max_steps=self.config.max_steps,
        )
        while self.state.step_count < self.state.max_steps:
            self.check_deadline()
            available = self.available()
            authorizer = ActionAuthorizer(
                self.runtime.registry, available=available, sources=frozenset(self.runtime.retrievers),
            )
            decision = None
            try:
                if self.config.automatic_single_actions and len(available) == 1 and available <= _AUTOMATIC:
                    decision = ActionDecision(action=next(iter(available)))
                    self.trace.emit(E.STATE_TRANSITION, "action_determined", tool=decision.action)
                else:
                    decision = self.propose(available)
                self.trace.emit(E.STATE_TRANSITION, "action_proposed", tool=decision.action)
                grant = authorizer.authorize(decision, state=self.state, session=self.session)
                if grant.action in _RETRIEVALS and self.retrieval_key(dict(grant.arguments)) in self.seen_retrievals:
                    raise RepeatedAction
            except AccessDenied:
                self.trace.emit(E.ERROR, "action_denied", tool=decision.action, error=TraceErrorCode.ACCESS_DENIED)
                raise
            except (ValueError, RepeatedAction) as exc:
                reason = "repeated_action" if isinstance(exc, RepeatedAction) else "invalid_action"
                self.trace.emit(
                    E.ERROR, reason, tool=decision.action if decision else None, error=TraceErrorCode.INVALID_INPUT,
                )
                self.action_errors += 1
                self.model_feedback = reason
                if self.action_errors > self.config.max_action_repairs:
                    return self.response(S.ERROR, reason)
                continue
            self.trace.emit(E.STATE_TRANSITION, "action_authorized", tool=grant.action)
            self.model_feedback = None
            outcome = self.execute(grant, authorizer)
            if outcome is not None:
                return outcome
        return self.response(S.ERROR, "max_steps")

    def available(self) -> frozenset[AgentAction]:
        if self.route is None:
            return frozenset({A.RESOLVE_PROJECT})
        if self.route.projects is None:
            return frozenset({A.ASK_CLARIFICATION})
        if not self.retrieved:
            return frozenset({A.GET_VERSION_HISTORY if self.route.intent == "history" else A.SEARCH_KNOWLEDGE})
        if self.assessment is None:
            return frozenset({A.ASSESS_EVIDENCE})
        if self.verified is not None:
            return frozenset({A.REQUEST_CONFIRMATION if self.conflicting() else A.FINISH})
        result = set()
        if self.conflicting():
            result.add(A.REQUEST_CONFIRMATION)
        elif not self.assessment.sufficient or self.answer_attempts > self.config.max_answer_repairs:
            result.add(A.FINISH)
        if (
            (self.assessment.sufficient or self.conflicting() or self.assessment.recommended_action == A.GENERATE_ANSWER)
            and self.assessment.eligible_evidence_ids - self.assessment.conflicting_evidence_ids
            and self.answer_attempts <= self.config.max_answer_repairs
        ):
            result.add(A.GENERATE_ANSWER)
        if not self.assessment.sufficient and self.additional < self.config.max_additional_retrievals:
            result.add(A.RETRIEVE_ADDITIONAL_EVIDENCE)
        if self.assessment.recommended_action == A.ASK_CLARIFICATION and not self.assessment.sufficient and not self.conflicting():
            result.add(A.ASK_CLARIFICATION)
        return frozenset(result)

    def conflicting(self) -> bool:
        return bool(self.assessment and self.assessment.conflicting_evidence_ids)

    def summarize(self) -> str | None:
        questions = [turn.content[:320] for turn in self.session.conversation_history if turn.role == "user"]
        return "\n".join(questions[-3:]) if questions else None

    def propose(self, available: frozenset[AgentAction]) -> ActionDecision:
        assessment = self.assessment
        functions = self.runtime.registry.functions(available)
        context = ContextPackage(
            system_instructions=_PLANNER_SYSTEM, user_query=self.state.request.query,
            session_summary=self.summarize() if self.route and self.route.projects is not None else None,
            available_tools=available, token_budget=ContextTokenBudget(
                max_input_tokens=self.config.token_budget, estimated_input_tokens=0,
            ),
        )
        hint = self.route or self.runtime.router.resolve(self.original.query, self.session, self.pending)
        payload = {
            "suggested_projects": sorted(hint.projects) if hint.projects is not None else None,
            "candidate_projects": sorted(hint.candidates),
            "intent_hint": hint.intent,
            "tool_history": [call.tool_name for call in self.state.tool_history],
            "assessment": None if assessment is None else {
                "sufficient": assessment.sufficient,
                "missing_count": len(assessment.missing_information),
                "conflict_count": len(assessment.conflicting_evidence_ids),
                "recommended_action": (
                    assessment.recommended_action if assessment.recommended_action in available else None
                ),
            },
            "additional_sources": sorted(self.runtime.retrievers) if A.RETRIEVE_ADDITIONAL_EVIDENCE in available else (),
            "feedback": self.model_feedback, "repair_needed": self.repair is not None,
        }
        planner = StructuredRuntimePlanner(
            payload=payload, functions=functions, native=self.runtime.native,
            json_mode=self.runtime.json_mode and not self.json_disabled, max_tokens=self.config.max_action_tokens,
            complete=lambda request, native_functions: self.complete(
                request, functions=native_functions, label="plan_model",
            ).content,
        )
        return planner.propose(state=self.state, context=context)

    def complete(
        self, request: LLMRequest, *, label: str, functions: tuple[dict, ...] = (), inline: bool = False,
    ) -> LLMResponse:
        request = request.model_copy(update={
            "temperature": self.config.temperature,
            **({"response_format": None} if self.json_disabled else {}),
        })
        try:
            return self._complete(request, label=label, functions=functions, inline=inline)
        except ModelError as exc:
            if request.response_format is None or exc.status_code not in {400, 415, 422}:
                raise
            self.json_disabled = True
            self.trace.emit(E.STATE_TRANSITION, "structured_text_fallback")
            return self._complete(
                request.model_copy(update={"response_format": None}),
                label=label, functions=functions, inline=inline,
            )

    def _complete(self, request, *, label, functions, inline) -> LLMResponse:
        provider = self.runtime.provider
        self.check_deadline()
        if self.model_calls >= self.config.max_model_calls:
            raise BudgetExceeded("max_model_calls")
        estimated = estimate_request(request, json.dumps(functions, ensure_ascii=False) if functions else "")
        if estimated + request.max_completion_tokens > self.config.token_budget - self.token_used:
            raise BudgetExceeded("token_budget")
        reservation = estimated + request.max_completion_tokens
        self.token_used += reservation
        self.model_calls += 1
        self.origins.add(provider.origin)
        started = perf_counter()
        try:
            def invoke():
                if functions:
                    return provider.complete_action(request, functions=functions)
                return provider.complete(request)

            response = invoke() if inline else self.call(invoke)
        except TimeoutError:
            self.model_error(label, provider.origin, ModelErrorCode.TIMEOUT, started)
            raise ModelError(ModelErrorCode.TIMEOUT) from None
        except BudgetExceeded:
            self.model_error(label, provider.origin, ModelErrorCode.TIMEOUT, started)
            raise
        except ModelError as exc:
            self.model_error(label, provider.origin, exc.code, started, http_status=exc.status_code)
            if exc.code == ModelErrorCode.INVALID_RESPONSE and not inline:
                raise ValueError("model returned an invalid response") from None
            raise
        except Exception:
            self.model_error(label, provider.origin, ModelErrorCode.TRANSPORT, started)
            raise ModelError(ModelErrorCode.TRANSPORT) from None
        self.token_used -= reservation
        self.origins.add(response.origin)
        usage = response.usage
        self.token_used += (
            max(usage.total_tokens, usage.prompt_tokens + usage.completion_tokens) if usage else
            estimated + len(response.content.encode())
        )
        self.trace.emit(E.MODEL_CALL, label, origin=response.origin, usage=usage, duration=(perf_counter() - started) * 1000)
        if self.token_used > self.config.token_budget:
            raise BudgetExceeded("token_budget")
        if response.finish_reason == "length" and not inline:
            raise ValueError("model response was truncated")
        return response

    def model_error(self, label, origin, code, started, *, http_status=None):
        self.trace.emit(
            E.MODEL_CALL, label, origin=origin, error=code,
            duration=(perf_counter() - started) * 1000, http_status=http_status,
        )


    def execute(self, grant, authorizer):
        action = grant.action
        started = perf_counter()
        self.action_deadline = monotonic() + self.config.tool_timeout_seconds
        handlers = {
            A.RESOLVE_PROJECT: lambda params: self.output(self.runtime.router.resolve(
                self.original.query, self.session, self.pending, **params,
            )),
            A.SEARCH_KNOWLEDGE: self.retrieve,
            A.GET_VERSION_HISTORY: self.retrieve,
            A.RETRIEVE_ADDITIONAL_EVIDENCE: self.retrieve,
            A.ASSESS_EVIDENCE: lambda _: self.output(self.assess()),
            A.GENERATE_ANSWER: lambda _: self.generate(self.available()),
            A.ASK_CLARIFICATION: self.clarify,
            A.REQUEST_CONFIRMATION: self.request_confirmation,
            A.FINISH: lambda _: ({}, ()),
        }
        try:
            result = BoundToolExecutor(authorizer, handlers).execute(grant, state=self.state, session=self.session)
        except (ModelError, BudgetExceeded):
            self.trace.emit(E.TOOL_CALL, "tool_interrupted", tool=action, duration=(perf_counter() - started) * 1000)
            raise
        except AccessDenied:
            raise
        except Exception:
            result = ToolResult(
                tool_name=action, success=False, error=ToolErrorCode.BACKEND,
                duration_ms=(perf_counter() - started) * 1000,
            )
        finally:
            self.action_deadline = None
        self.state = self.state.model_copy(update={
            "step_count": grant.step_number,
            "tool_history": (*self.state.tool_history, ToolCall(
                step_id=str(grant.step_number), tool_name=action, succeeded=result.success,
            )),
        })
        label = "tool_succeeded"
        if not result.success:
            label = "tool_timeout" if result.error == ToolErrorCode.TIMEOUT else "tool_failed"
        self.trace.emit(
            E.RETRIEVAL if action in _RETRIEVALS else E.TOOL_CALL, label,
            tool=action, duration=result.duration_ms, projects=len(self.state.resolved_projects),
            items=len(result.evidence_ids), evidence_ids=result.evidence_ids, error=_TOOL_ERRORS.get(result.error),
        )
        if not result.success:
            if result.error == ToolErrorCode.ACCESS_DENIED:
                return self.response(S.ACCESS_DENIED, "access_denied")
            return self.response(S.ERROR, "tool_timeout" if result.error == ToolErrorCode.TIMEOUT else "tool_failure")
        response = self.apply(action, result.structured_output)
        if response is not None:
            status = (
                AgentStatus.BLOCKED if response.status in {S.NEEDS_CLARIFICATION, S.NEEDS_CONFIRMATION} else
                AgentStatus.COMPLETED
            )
            self.state = self.state.model_copy(update={"status": status})
        self.trace.emit(
            E.STATE_TRANSITION, "state_updated", tool=action, projects=len(self.state.resolved_projects),
            items=len(self.state.evidence), status=self.state.status,
        )
        return response

    @staticmethod
    def output(value):
        return value.model_dump(mode="json"), ()

    def retrieval_query(self, params: dict) -> str:
        if params.get("query") is not None:
            return params["query"]
        query = self.state.request.query
        if self.pending is None and self.runtime.router.followup(self.original.query):
            summary = self.summarize()
            if summary is not None:
                query = f"前文业务对象：{summary}\n当前问题：{query}"
        return query

    def retrieval_key(self, params: dict) -> tuple[str, str, str]:
        return (
            self.route.intent, params.get("source", "primary"),
            " ".join(self.retrieval_query(params).casefold().split()),
        )

    def retrieve(self, params: dict) -> tuple[dict, tuple[str, ...]]:
        request = RetrievalRequest(
            query=self.retrieval_query(params), project_ids=self.state.resolved_projects,
            user_context=self.state.request.user_context, as_of=self.state.request.as_of,
            top_k=self.config.top_k, include_history=self.route.intent == "history",
            include_pending=self.route.intent == "pending",
        )
        snapshot = self.session.knowledge_snapshot_id
        request_id = f"{self.trace.trace_id}:{self.state.step_count + 1}"
        policy = self.runtime.permission_policy
        retriever = self.runtime.retrievers[params.get("source", "primary")]
        grant = self.call(lambda: policy.authorize(request, request_id=request_id, snapshot_id=snapshot))
        if (
            grant.request_id != request_id or grant.knowledge_snapshot_id != snapshot
            or grant.project_ids != request.project_ids or grant.as_of != request.as_of
            or grant.include_history != request.include_history or grant.include_pending != request.include_pending
            or grant.query != request.query or grant.top_k != request.top_k
        ):
            raise BackendError("retrieval grant binding mismatch")
        result = self.call(lambda: retriever.retrieve(grant))
        if result.request_id != request_id or result.retrieval_metadata.knowledge_snapshot_id != snapshot:
            raise BackendError("retrieval result binding mismatch")
        if any(
            item.knowledge_id not in grant.candidate_knowledge_ids
            or item.project_id is not None and item.project_id not in grant.project_ids
            or item.eligibility not in _RULES[self.route.intent]
            for item in result.evidence
        ):
            raise AccessDenied("retrieval output was outside the granted scope")
        self.seen_retrievals.add(self.retrieval_key(params))
        return (
            {"evidence": [item.model_dump(mode="json") for item in result.evidence]},
            tuple(item.evidence_id for item in result.evidence),
        )

    def evidence_session(self) -> RuntimeSessionState:
        return self.session.model_copy(update={"conversation_history": self.state.request.conversation_history})

    def assess(self) -> EvidenceAssessment:
        state, session = self.state, self.evidence_session()
        assessment = self.call(lambda: self.runtime.engine.assess(state=state, session=session))
        visible = {item.evidence_id for item in state.evidence}
        if not (assessment.eligible_evidence_ids | assessment.conflicting_evidence_ids) <= visible:
            raise AccessDenied("assessment referenced inaccessible evidence")
        return assessment

    def generate(self, available: frozenset[AgentAction]) -> tuple[dict, tuple[str, ...]]:
        state, session, assessment = self.state, self.evidence_session(), self.assessment
        reserve = self.config.max_answer_tokens
        remaining = self.config.token_budget - self.token_used - reserve
        if remaining <= 0:
            raise BudgetExceeded("token_budget")
        budget = ContextTokenBudget(max_input_tokens=remaining, estimated_input_tokens=0, reserved_output_tokens=reserve)
        try:
            context = self.call(lambda: self.runtime.engine.build_context(
                state=state, session=session, assessment=assessment, available_tools=available, budget=budget,
            ))
        except ValueError as exc:
            if hasattr(exc, "required_tokens") and hasattr(exc, "max_input_tokens"):
                raise BudgetExceeded("token_budget") from None
            raise
        if (
            context.user_query != state.request.query or context.available_tools != available
            or context.token_budget.max_input_tokens > budget.max_input_tokens
        ):
            raise AccessDenied("answer context binding mismatch")
        authorized = {item.evidence_id: item for item in state.evidence}
        visible = {
            item.evidence_id: item
            for item in (*context.active_evidence, *context.historical_evidence, *context.pending_evidence)
        }
        if any(authorized.get(key) != item for key, item in visible.items()) or any(
            not set(conflict.evidence_ids) <= assessment.conflicting_evidence_ids for conflict in context.conflict_summary
        ):
            raise AccessDenied("answer context contained inaccessible evidence")
        keys = visible.keys() & (assessment.eligible_evidence_ids - assessment.conflicting_evidence_ids)
        render = getattr(self.runtime.engine, "answer_messages", None)
        if render is None:
            request = answer_request(
                context, max_tokens=reserve, repair=self.repair, json_mode=self.runtime.json_mode,
                support_ids=tuple(sorted(keys)), as_of=state.request.as_of.isoformat(),
                prior_questions=self.summarize(),
            )
        else:
            messages = render(context)
            if self.repair:
                messages = (*messages, ChatMessage(role="user", content=self.repair))
            request = LLMRequest(
                messages=messages, max_completion_tokens=reserve,
                response_format="json_object" if self.runtime.json_mode else None,
            )
        self.trace.emit(
            E.STATE_TRANSITION, "context_budget", input_items=context.token_budget.max_input_tokens,
            items=context.token_budget.estimated_input_tokens, evidence_ids=tuple(sorted(visible)),
        )
        try:
            draft = parse_model_json(AnswerDraft, self.complete(request, label="answer_model").content)
        except ValueError:
            return {"repair": "请按指定 JSON 结构和证据 ID 回答。"}, ()
        if draft.status == "insufficient_evidence":
            return {"insufficient": True}, ()
        if any(
            citation.evidence_id not in keys or visible[citation.evidence_id].source_uri != citation.source_uri
            for citation in draft.citations
        ):
            return {"repair": "仅引用本次提供的可用证据及其来源，避免使用冲突证据。"}, ()
        citations = tuple({item.evidence_id: item for item in draft.citations}.values())
        response = self.response(S.ANSWERED, "answered", answer=draft.answer, citations=citations)
        verification = self.call(lambda: self.runtime.engine.verify(response=response, context=context))
        self.trace.emit(
            E.STATE_TRANSITION, verification.status, tool=A.GENERATE_ANSWER,
            evidence_ids=tuple(item.evidence_id for item in citations),
            items=len(verification.unsupported_claims) + len(verification.conflicting_claims),
        )
        if verification.status == VerificationStatus.VERIFIED:
            return {"response": response.model_dump(mode="json")}, tuple(item.evidence_id for item in citations)
        if verification.status == VerificationStatus.INSUFFICIENT_EVIDENCE:
            return {"insufficient": True}, ()
        return {"repair": verification.repair_recommendation or "仅陈述可被引用证据支持的结论。"}, ()


    def apply(self, action: AgentAction, output: dict) -> AgentResponse | None:
        if action == A.RESOLVE_PROJECT:
            self.apply_route(Route.model_validate(output))
        elif action in _RETRIEVALS:
            self.apply_retrieval(output, additional=action == A.RETRIEVE_ADDITIONAL_EVIDENCE)
        elif action == A.ASSESS_EVIDENCE:
            self.assessment = EvidenceAssessment.model_validate(output)
            conflict_ids = sorted(self.assessment.conflicting_evidence_ids)
            conflicts = ()
            if len(conflict_ids) == 2:
                conflicts = (EvidenceConflict(
                    evidence_ids=(conflict_ids[0], conflict_ids[1]), description="存在尚未解决的规则冲突",
                ),)
            self.state = self.state.model_copy(update={
                "missing_information": self.assessment.missing_information, "conflicts": conflicts,
            })
            self.trace.emit(
                E.STATE_TRANSITION, "evidence_assessed", tool=action,
                items=len(self.assessment.eligible_evidence_ids),
                evidence_ids=tuple(sorted(self.assessment.conflicting_evidence_ids)),
            )
        elif action == A.GENERATE_ANSWER:
            self.answer_attempts += 1
            if "response" in output:
                self.verified = AgentResponse.model_validate(output["response"])
            else:
                self.repair = output.get("repair")
                if output.get("insufficient"):
                    self.answer_attempts = self.config.max_answer_repairs + 1
                self.trace.emit(
                    E.STATE_TRANSITION, "answer_repair_required" if self.repair else "answer_unverified",
                    tool=action,
                )
        elif action == A.FINISH:
            if self.verified is not None:
                return self.response(S.ANSWERED, "answered", answer=self.verified.answer, citations=self.verified.citations)
            reason = "answer_unverified" if self.answer_attempts else "evidence_insufficient"
            if self.route.intent == "pending" and self.state.evidence and all(
                item.eligibility == EvidenceEligibility.PENDING_BACKGROUND for item in self.state.evidence
            ):
                reason = "pending_evidence_only"
            return self.response(S.INSUFFICIENT_EVIDENCE, reason)
        elif action == A.ASK_CLARIFICATION:
            if not output:
                return self.response(S.INSUFFICIENT_EVIDENCE, "clarification_limit")
            self.clarification = ClarificationState.model_validate(output)
            self.pending = PendingTask(
                query=self.state.request.query, as_of=self.state.request.as_of, project_ids=self.route.projects,
                candidate_project_ids=self.route.candidates, intent=self.route.intent,
            )
            return self.response(
                S.NEEDS_CLARIFICATION, "clarification_required", clarification_question=self.clarification.question,
            )
        elif action == A.REQUEST_CONFIRMATION:
            return self.confirm(PendingConfirmation.model_validate(output))
        return None

    def apply_route(self, route: Route) -> None:
        self.route = route
        scope = route.projects
        self.trace.emit(E.STATE_TRANSITION, route.reason, tool=A.RESOLVE_PROJECT, projects=len(scope or ()))
        if scope is None:
            return
        previous_scope = self.session.confirmed_project_ids
        if not previous_scope and not self.session.global_scope_confirmed and self.session.current_project:
            previous_scope = frozenset({self.session.current_project})
        changed = scope != previous_scope
        history = () if changed else self.session.conversation_history
        self.session = self.session.model_copy(update={
            "confirmed_project_ids": scope, "conversation_history": history,
            "global_scope_confirmed": not scope,
        })
        user_history = tuple(turn for turn in history if turn.role == "user")
        self.state = self.state.model_copy(update={
            "resolved_projects": scope, "intent": route.intent,
            "request": self.state.request.model_copy(update={"conversation_history": user_history}),
        })
        if changed:
            self.trace.emit(E.STATE_TRANSITION, "project_scope_changed", projects=len(scope))

    def apply_retrieval(self, output: dict, *, additional: bool) -> None:
        combined = {item.evidence_id: item for item in self.state.evidence}
        for payload in output["evidence"]:
            item = Evidence.model_validate(payload)
            prior = combined.setdefault(item.evidence_id, item)
            if prior.model_dump(exclude={"retrieval_score"}) != item.model_dump(exclude={"retrieval_score"}):
                raise BackendError("evidence ID changed within the same snapshot")
        self.state = self.state.model_copy(update={
            "evidence": tuple(combined.values()), "conflicts": (), "missing_information": (),
        })
        self.assessment = None
        self.retrieved = True
        self.additional += int(additional)

    def clarify(self, _):
        attempts = self.session.clarification.attempts if self.pending is not None else 0
        if attempts >= self.config.max_clarifications:
            return {}, ()
        question = (
            self.runtime.router.clarification(self.route.candidates) if self.route.projects is None
            else "请补充要查询的业务对象、适用场景或其他有助于定位规则的信息。"
        )
        missing = self.assessment.missing_information if self.assessment is not None else ("project",)
        return self.output(ClarificationState(question=question, missing_information=missing, attempts=attempts + 1))

    def request_confirmation(self, _):
        return self.output(PendingConfirmation(
            request_id=uuid4().hex, query_id=self.original.query_id, trace_id=self.trace.trace_id,
            knowledge_snapshot_id=self.session.knowledge_snapshot_id, as_of=self.state.request.as_of,
            project_ids=self.state.resolved_projects,
            conflicting_evidence_ids=self.assessment.conflicting_evidence_ids,
        ))

    def confirm(self, confirmation: PendingConfirmation) -> AgentResponse:
        self.confirmation = confirmation
        partial = {}
        if self.verified is not None:
            partial = {
                "answer": f"{self.verified.answer}\n\n存在尚未解决的规则冲突，相关结论仍待确认。",
                "citations": self.verified.citations,
            }
        return self.response(
            S.NEEDS_CONFIRMATION, "knowledge_conflict", confirmation_request_id=confirmation.request_id, **partial,
        )

    def response(self, status: ResponseStatus, reason: str, **kwargs) -> AgentResponse:
        metadata = {"reason": reason, "model_calls": self.model_calls}
        if self.state is not None:
            metadata["tool_steps"] = self.state.step_count
            if status not in {S.ACCESS_DENIED, S.ERROR}:
                metadata["resolved_project_ids"] = sorted(self.state.resolved_projects)
                metadata["as_of"] = self.state.request.as_of.isoformat()
        return AgentResponse(
            status=status, trace_id=self.trace.trace_id, model_origins=frozenset(self.origins),
            metadata=metadata, **kwargs,
        )

    def next_session(self, response: AgentResponse) -> RuntimeSessionState:
        history = self.session.conversation_history
        if response.status != S.NEEDS_CLARIFICATION:
            history = (*history, ConversationTurn(role="user", content=self.state.request.query))
            if response.answer is not None:
                history = (*history, ConversationTurn(role="assistant", content=response.answer))
        confirmations = self.session.confirmations
        if self.confirmation is not None:
            confirmations = (*confirmations, self.confirmation)
        return self.session.model_copy(update={
            "conversation_history": history[-self.config.history_turns:],
            "pending_task": self.pending if response.status == S.NEEDS_CLARIFICATION else None,
            "clarification": self.clarification if response.status == S.NEEDS_CLARIFICATION else None,
            "confirmations": confirmations,
            "updated_at": datetime.now(UTC),
        })
