"""Server-side scope resolution from direct mentions, session hints and intent."""

import re
from collections.abc import Mapping
from typing import Literal

from contextguard.contracts import AccessDenied, SessionState
from contextguard.contracts.common import ContractModel
from contextguard.harness.session import PendingTask, RuntimeSessionState

Intent = Literal["current", "history", "pending"]

_DEFAULT_ALIASES = {
    "merchant_growth": ("商家增长", "商家项目", "商家增长项目"),
    "creator_marketing": ("达人营销", "创作者营销", "达人项目"),
    "user_growth": ("用户增长", "用户增长项目", "用户项目"),
}
_DEFAULT_TERMS = {
    "merchant_growth": ("首单补贴", "试运营准入", "发放批次", "重复主体", "履约窗口", "活跃店"),
    "creator_marketing": ("达人结算", "达人佣金", "达人招募", "素材授权"),
    "user_growth": ("首购券", "观测口径", "新客留存", "拉新券"),
}
_GLOBAL = re.compile(r"(?:全局|通用|跨团队|全公司)(?:知识|规则|政策|流程|要求|规范|口径|适用)?|(?<!\w)global(?!\w)", re.I)
_COMPARE = re.compile(r"比较|对比|分别|区别|异同|差别|各项目|compare|versus", re.I)
_HISTORY = re.compile(r"历史|过去|旧版|旧规则|当时|此前|之前|原先|上一版|改版前|historical|previous|\d{4}[-年]\d{1,2}[-月]\d{1,2}", re.I)
_PENDING = re.compile(r"待确认|未批准|未生效|拟议|草案|变更提案|pending|draft", re.I)
_CURRENT = re.compile(r"当前|现行|现在|目前|最新版|今天|current", re.I)
_FOLLOWUP = re.compile(r"^(?:那|那么|还有|其中|上述|刚才|前面|这个|这项|它|这些|what about|and\b)", re.I)
_SWITCH = re.compile(r"切换|换到|改问|另一个问题|switch to", re.I)


def _contains(query: str, term: str) -> bool:
    if term.isascii():
        return re.search(r"(?<![a-z0-9_])" + re.escape(term) + r"(?![a-z0-9_])", query, re.I) is not None
    return term in query


class Route(ContractModel):
    projects: frozenset[str] | None
    candidates: frozenset[str] = frozenset()
    intent: Intent
    reason: str


class ProjectRouter:
    def __init__(
        self, *, aliases: Mapping[str, tuple[str, ...]] | None = None,
        terms: Mapping[str, tuple[str, ...]] | None = None,
    ) -> None:
        self.aliases = dict(_DEFAULT_ALIASES if aliases is None else aliases)
        self.terms = dict(_DEFAULT_TERMS if terms is None else terms)

    def explicit(self, text: str, allowed: frozenset[str]) -> frozenset[str]:
        return frozenset(
            project for project in self.aliases.keys() | self.terms.keys() | allowed
            if any(_contains(text, name) for name in (project, *self.aliases.get(project, ())))
        )

    @staticmethod
    def followup(text: str) -> bool:
        return _FOLLOWUP.search(text) is not None

    @staticmethod
    def switching(text: str) -> bool:
        return _SWITCH.search(text) is not None

    def resolve(
        self, query: str, session: SessionState, pending: PendingTask | None,
        *, scope: str = "auto", intent: Intent | None = None,
    ) -> Route:
        allowed = session.identity.allowed_projects
        explicit = self.explicit(query, allowed)
        if not explicit <= allowed:
            raise AccessDenied("project access denied")
        resumed = pending is not None
        task = pending.query if resumed else query
        if resumed and not self.explicit(task, allowed) <= allowed:
            raise AccessDenied("project access denied")
        temporal = self._intent(task, pending.intent if resumed else intent)
        if resumed and pending.project_ids is not None and not explicit and not (
            _GLOBAL.search(query) and not pending.project_ids
        ):
            if not pending.project_ids <= allowed:
                raise AccessDenied("pending scope exceeds project access")
            return Route(projects=pending.project_ids, intent=temporal, reason="clarification_scope")
        if explicit:
            return self._choose(explicit, query, temporal, "explicit_project")
        if _GLOBAL.search(query) and not resumed:
            return Route(projects=frozenset(), intent=temporal, reason="global_knowledge")
        if resumed and _GLOBAL.search(query):
            return Route(projects=frozenset(), intent=temporal, reason="clarification_global")
        mentions = frozenset(
            project for project, terms in self.terms.items()
            if project in allowed and any(_contains(query, term) for term in terms)
        )
        if mentions:
            return self._choose(mentions, query, temporal, "business_term")
        if resumed and pending.candidate_project_ids:
            return Route(
                projects=None, candidates=pending.candidate_project_ids & allowed,
                intent=temporal, reason="ambiguous_project",
            )
        if scope == "clarify":
            return Route(projects=None, candidates=allowed, intent=temporal, reason="ambiguous_project")
        if scope == "global" and len(allowed) <= 1 and not session.current_project and not session.confirmed_project_ids:
            return Route(projects=frozenset(), intent=temporal, reason="model_global")
        if isinstance(session, RuntimeSessionState) and session.global_scope_confirmed:
            return Route(projects=frozenset(), intent=temporal, reason="confirmed_global")
        if session.confirmed_project_ids:
            return Route(projects=session.confirmed_project_ids, intent=temporal, reason="confirmed_project")
        if session.current_project is not None:
            return Route(projects=frozenset({session.current_project}), intent=temporal, reason="session_project")
        if len(allowed) <= 1:
            return Route(projects=allowed, intent=temporal, reason="authorized_default")
        return Route(projects=None, candidates=allowed, intent=temporal, reason="ambiguous_project")

    @staticmethod
    def _intent(query: str, suggested: Intent | None) -> Intent:
        if _PENDING.search(query):
            return "pending"
        if _HISTORY.search(query) and not _CURRENT.search(query):
            return "history"
        if _CURRENT.search(query) and not _HISTORY.search(query):
            return "current"
        return suggested or "current"

    @staticmethod
    def _choose(
        projects: frozenset[str], text: str, intent: Intent, reason: str,
    ) -> Route:
        if len(projects) == 1:
            return Route(projects=projects, intent=intent, reason=reason)
        if _COMPARE.search(text):
            return Route(projects=projects, intent=intent, reason="project_comparison")
        return Route(projects=None, candidates=projects, intent=intent, reason="ambiguous_project")

    def clarification(self, candidates: frozenset[str]) -> str:
        if candidates:
            names = [next(iter(self.aliases.get(project, ())), project) for project in sorted(candidates)]
            return f"请确认要查询哪个项目（{'、'.join(names)}），或说明你要查全局规则。"
        return "请说明这条问题属于哪个项目，或确认你要查全局规则。"
