"""Service entry points for the session-aware knowledge agent."""

from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from uuid import uuid4

from contextguard.contracts import (
    AccessDenied, AgentResponse, AgentStatus, BackendError, EvidenceEngine, LLMProvider,
    ModelError, ModelErrorCode, PermissionPolicy, QueryRequest, ResponseStatus, Retriever, SessionState,
    SessionStore, TraceErrorCode, TraceEventType, TraceRecorder, WriteConflict,
)
from contextguard.harness.session import InMemorySessionStore, RuntimeSessionState
from contextguard.harness.session.store import check_identity, new_session
from contextguard.tools import ToolRegistry

from .limits import BudgetExceeded, DependencyPool, RuntimeConfig
from .model import ActionMode
from .observe import TurnTrace
from .routing import ProjectRouter
from .turn import ACTIVE_TURN, Turn

S = ResponseStatus


class KnowledgeAgentRuntime:
    """Implements AgentRuntime and AgentRunner with injected infrastructure."""

    def __init__(
        self, *, provider: LLMProvider, permission_policy: PermissionPolicy, retriever: Retriever,
        evidence_engine: EvidenceEngine, trace_recorder: TraceRecorder,
        snapshot_id: Callable[[], str] | None = None, sessions: SessionStore | None = None,
        router: ProjectRouter | None = None, config: RuntimeConfig | None = None,
        action_mode: ActionMode = "auto", additional_retrievers: Mapping[str, Retriever] | None = None,
    ) -> None:
        native = callable(getattr(provider, "complete_action", None))
        if action_mode not in {"auto", "native", "json", "text"} or (action_mode == "native" and not native):
            raise ValueError("unsupported model action mode")
        if additional_retrievers is not None and "primary" in additional_retrievers:
            raise ValueError("primary retriever is configured separately")
        self.provider = provider
        self.permission_policy = permission_policy
        self.retrievers = {"primary": retriever, **(additional_retrievers or {})}
        self.engine = evidence_engine
        self.recorder = trace_recorder
        self.snapshot_id = snapshot_id
        self.sessions = sessions if sessions is not None else InMemorySessionStore()
        self.router = router if router is not None else ProjectRouter()
        self.config = config if config is not None else RuntimeConfig()
        self.native = action_mode == "native" or (action_mode == "auto" and native)
        self.json_mode = action_mode != "text"
        self.registry = ToolRegistry()
        self.pool = DependencyPool(self.config.dependency_workers)

    def close(self, *, wait_for_workers: bool = False) -> None:
        self.pool.close(wait_for_workers=wait_for_workers)

    def run(self, request: QueryRequest) -> AgentResponse:
        return self._run(request, supplied=None)

    def run_in_session(self, request: QueryRequest, *, session: SessionState) -> AgentResponse:
        return self._run(request, supplied=session)

    def _run(self, request: QueryRequest, *, supplied: SessionState | None) -> AgentResponse:
        trace = TurnTrace(self.recorder, uuid4().hex)
        turn = Turn(self, request, trace)
        token = ACTIVE_TURN.set(turn)
        try:
            return self._execute_turn(request, supplied, turn, trace)
        finally:
            ACTIVE_TURN.reset(token)

    def _execute_turn(self, request, supplied, turn, trace) -> AgentResponse:
        try:
            trace.emit(
                TraceEventType.STATE_TRANSITION, "request", input_items=len(request.query),
                status=AgentStatus.RUNNING,
            )
            if supplied is not None:
                check_identity(supplied.identity, request.user_context)
            previous = turn.call(lambda: self.sessions.get(request.user_context))
            seed = previous if previous is not None else supplied
            if supplied is not None:
                snapshot = supplied.knowledge_snapshot_id
            elif self.snapshot_id is not None:
                snapshot = turn.call(self.snapshot_id)
            elif seed is not None:
                snapshot = seed.knowledge_snapshot_id
            else:
                raise BackendError("snapshot binding required")
            session, reset = self._prepare_session(request, snapshot, seed)
            if reset is not None:
                trace.emit(TraceEventType.STATE_TRANSITION, reset)
            response = turn.run(session)
            turn.check_deadline()
            if response.status not in {S.ACCESS_DENIED, S.ERROR}:
                self.sessions.save(turn.next_session(response), previous=previous)
        except AccessDenied:
            response = turn.response(S.ACCESS_DENIED, "access_denied")
        except WriteConflict:
            response = turn.response(S.ERROR, "session_conflict")
        except BudgetExceeded as exc:
            response = turn.response(S.ERROR, exc.reason)
        except ModelError as exc:
            reason = (
                "request_budget_exhausted" if exc.code == ModelErrorCode.REQUEST_BUDGET
                else "model_failure"
            )
            response = turn.response(S.ERROR, reason)
        except TimeoutError:
            response = turn.response(S.ERROR, "tool_timeout")
        except Exception:
            response = turn.response(S.ERROR, "backend_failure")
        try:
            error = {
                "access_denied": TraceErrorCode.ACCESS_DENIED, "session_conflict": TraceErrorCode.WRITE_CONFLICT,
                "backend_failure": TraceErrorCode.BACKEND, "tool_timeout": TraceErrorCode.BACKEND,
            }.get(response.metadata["reason"])
            trace.emit(
                TraceEventType.STATE_TRANSITION, response.metadata["reason"], status=response.status,
                duration=turn.elapsed(), error=error,
            )
        except BackendError:
            return turn.response(S.ERROR, "trace_failure")
        return response

    def _prepare_session(
        self, request: QueryRequest, snapshot: str, seed: SessionState | None,
    ) -> tuple[RuntimeSessionState, str | None]:
        identity = request.user_context
        if seed is None:
            return new_session(identity, snapshot), "session_created"
        check_identity(seed.identity, identity)
        idle = self.config.idle_timeout_seconds
        if (
            idle is not None and isinstance(seed, RuntimeSessionState) and seed.updated_at is not None
            and (datetime.now(UTC) - seed.updated_at).total_seconds() >= idle
        ):
            return new_session(identity, snapshot), "session_expired"
        data = seed.model_dump()
        data.update(identity=identity, current_project=identity.current_project, knowledge_snapshot_id=snapshot)
        if identity.current_project != seed.current_project:
            data.update(
                conversation_history=(), confirmed_project_ids=frozenset(), global_scope_confirmed=False,
                clarification=None, pending_task=None,
            )
            return RuntimeSessionState.model_validate(data), "server_project_changed"
        if snapshot != seed.knowledge_snapshot_id:
            data["conversation_history"] = tuple(
                turn for turn in seed.conversation_history if turn.role == "user"
            )
            return RuntimeSessionState.model_validate(data), "snapshot_changed"
        return RuntimeSessionState.model_validate(data), None
