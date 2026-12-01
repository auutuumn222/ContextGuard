"""Tool schemas, action grants, and per-step execution."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from time import perf_counter
from types import MappingProxyType
from typing import Annotated, Literal

from pydantic import Field, StringConstraints

from contextguard.contracts import (
    AccessDenied, ActionDecision, AgentAction, AgentState, AgentStatus, AuthorizedAgentAction, BackendError,
    RecordNotFound, SessionState, ToolErrorCode, ToolResult,
)
from contextguard.contracts.common import ContractModel

Action = AgentAction
QueryText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
SourceName = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9_-]{1,48}$")]


class NoArguments(ContractModel):
    pass


class ResolveArguments(ContractModel):
    scope: Literal["auto", "global", "clarify"] = "auto"
    intent: Literal["current", "history", "pending"] | None = None


class SearchArguments(ContractModel):
    query: QueryText | None = None


class AdditionalArguments(SearchArguments):
    source: SourceName = "primary"


@dataclass(frozen=True, slots=True)
class ToolSpec:
    description: str
    parameters: type[ContractModel]
    outcome: str


_SPECS = {
    Action.RESOLVE_PROJECT: ToolSpec(
        "识别授权项目和查询意图。比较、全局与历史建议由服务端核对。",
        ResolveArguments, "project_resolution",
    ),
    Action.SEARCH_KNOWLEDGE: ToolSpec("在已解析范围检索当前规则或待确认变化。", SearchArguments, "evidence"),
    Action.GET_VERSION_HISTORY: ToolSpec("按可信 as_of 检索历史版本。", SearchArguments, "evidence"),
    Action.RETRIEVE_ADDITIONAL_EVIDENCE: ToolSpec(
        "使用改写查询或指定已列出的补充来源。", AdditionalArguments, "evidence",
    ),
    Action.ASSESS_EVIDENCE: ToolSpec("评估证据充分性与冲突。", NoArguments, "assessment"),
    Action.ASK_CLARIFICATION: ToolSpec("向用户提出当前缺少的项目信息或业务细节。", NoArguments, "clarification"),
    Action.REQUEST_CONFIRMATION: ToolSpec("登记未解决的证据冲突。可附已核验的局部答案。", NoArguments, "confirmation"),
    Action.GENERATE_ANSWER: ToolSpec("根据已评估证据生成并核验答案。", NoArguments, "answer_verification"),
    Action.FINISH: ToolSpec("提交已核验答案或结束证据不足的任务。", NoArguments, "terminal"),
}
_IDENTITY_FIELDS = frozenset({
    "identity", "user_context", "user_id", "role", "allowed_projects", "current_project",
    "project_id", "project_ids", "resolved_projects", "as_of", "include_history",
    "include_pending", "knowledge_snapshot_id", "session_id",
})


class ToolRegistry:
    """Static schemas. No tool accepts caller, time or project ACL fields."""

    def __init__(self) -> None:
        self.specs: Mapping[AgentAction, ToolSpec] = MappingProxyType(_SPECS)

    def functions(self, available: frozenset[AgentAction]) -> tuple[dict, ...]:
        return tuple(
            {
                "name": action.value,
                "description": self.specs[action].description,
                "parameters": self.specs[action].parameters.model_json_schema(),
            }
            for action in sorted(available)
        )


class ActionAuthorizer:
    """Bind a checked proposal to the immutable state of a single runtime step."""

    def __init__(
        self, registry: ToolRegistry, *, available: frozenset[AgentAction], sources: frozenset[str],
    ) -> None:
        self.registry = registry
        self.available = available
        self.sources = sources

    def authorize(
        self, decision: ActionDecision, *, state: AgentState, session: SessionState,
    ) -> AuthorizedAgentAction:
        identity = state.request.user_context
        if identity != session.identity or not state.resolved_projects <= identity.allowed_projects:
            raise AccessDenied("action identity mismatch")
        if _IDENTITY_FIELDS & decision.arguments.keys():
            raise AccessDenied("action attempted to set protected scope")
        if (
            state.status != AgentStatus.RUNNING or state.step_count >= state.max_steps
            or decision.action not in self.available
        ):
            raise ValueError("action is unavailable in this state")
        params = self.registry.specs[decision.action].parameters.model_validate(
            decision.arguments, strict=True,
        ).model_dump()
        if params.get("source", "primary") not in self.sources:
            raise AccessDenied("unknown evidence source")
        return AuthorizedAgentAction(
            action=decision.action, query_id=state.request.query_id, session_id=session.session_id,
            step_number=state.step_count + 1, project_ids=state.resolved_projects,
            knowledge_snapshot_id=session.knowledge_snapshot_id, arguments=tuple(sorted(params.items())),
        )


Handler = Callable[[dict], tuple[dict, tuple[str, ...]]]


class BoundToolExecutor:
    """Execute one reviewed handler after checking its grant is still bound."""

    def __init__(self, authorizer: ActionAuthorizer, handlers: Mapping[AgentAction, Handler]) -> None:
        self.authorizer = authorizer
        self.handlers = handlers

    def execute(
        self, action: AuthorizedAgentAction, *, state: AgentState, session: SessionState,
    ) -> ToolResult:
        if not isinstance(action, AuthorizedAgentAction):
            raise AccessDenied("an action grant is required")
        try:
            expected = self.authorizer.authorize(
                ActionDecision(action=action.action, arguments=dict(action.arguments)),
                state=state, session=session,
            )
        except ValueError:
            raise AccessDenied("action grant is invalid for this step") from None
        if expected != action:
            raise AccessDenied("action grant does not match this step")
        started = perf_counter()
        output, ids = {}, ()
        error = None
        try:
            output, ids = self.handlers[action.action](dict(action.arguments))
        except AccessDenied:
            error = ToolErrorCode.ACCESS_DENIED
        except RecordNotFound:
            error = ToolErrorCode.NOT_FOUND
        except TimeoutError:
            error = ToolErrorCode.TIMEOUT
        except (TypeError, ValueError):
            error = ToolErrorCode.INVALID_ARGUMENTS
        except BackendError:
            error = ToolErrorCode.BACKEND
        return ToolResult(
            tool_name=action.action.value, success=error is None, error=error,
            structured_output=output, evidence_ids=ids, duration_ms=(perf_counter() - started) * 1000,
        )
