"""Independent implementation of the shared EvidenceEngine protocol."""

import json
from collections import defaultdict
from collections.abc import Callable
from secrets import token_bytes
from time import perf_counter
from typing import Literal

from pydantic import ValidationError

from contextguard.contracts import (
    AccessDenied, AgentAction, AgentResponse, AgentState, AnswerVerification, BackendError, ChatMessage,
    Citation, ContextPackage, ContextTokenBudget, EvidenceAssessment, EvidenceConflict,
    LLMProvider, LLMRequest, ModelError, ModelErrorCode, ModelOrigin, SessionState,
    SnapshotIndexRepository,
)
from contextguard.contracts.common import ContractModel, NonBlank
from contextguard.harness.context.package import (
    answer_messages, approximate_tokens, make_context, read_report,
)

from .conflicts import ConflictFinding, compare_evidence
from .eligibility import FORMAL_SOURCES, RULES, CheckedEvidence, check_evidence, historical
from .rules import (
    condition_dimension_set, condition_mentioned, coverage, model_directive, questions,
    relevance, rule_signals,
)
from .telemetry import Observer, StructuredModel, observe
from .verification import VerificationDetails, verify_answer


class _GeneratedAnswer(ContractModel):
    status: Literal["answered", "insufficient_evidence"]
    answer: NonBlank | None
    citations: tuple[Citation, ...]


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _conflict_details(finding: ConflictFinding) -> dict:
    return {
        "evidence_ids": [finding.left[0], finding.right[0]],
        "type": finding.kind,
        "fields": list(finding.fields),
        "recommendation": "Confirm applicable rules and precedence with the rule owner.",
    }


def _scope_gaps(
    units: tuple[str, ...], visible: dict[str, CheckedEvidence], blocked: frozenset[str],
) -> tuple[set[str], set[str], set[str]]:
    groups = defaultdict(list)
    for key, item in visible.items():
        if key not in blocked and item.evidence.eligibility in RULES:
            groups[item.record.knowledge_id].append(item)
    excluded = set()
    gaps = set()
    missing_context = set()
    question = " ".join(units)
    for items in groups.values():
        signals = rule_signals((items[0].record.content,))
        if not signals.conditions and not signals.condition_text:
            continue
        relevant = [unit for unit in units if any(relevance(unit, item)[0] for item in items)]
        specified = signals.conditions and not signals.condition_text and all(
            condition_mentioned(condition, question) for condition in signals.conditions
        )
        retrieved = rule_signals(tuple(item.evidence.content for item in items))
        if specified and signals.conditions <= retrieved.conditions and relevant:
            continue
        excluded.update(item.evidence.evidence_id for item in items)
        if specified:
            missing_context.update(relevant)
        elif not signals.conditions or signals.condition_text or not all(
            condition_dimension_set(condition, question) for condition in signals.conditions
        ):
            gaps.update(relevant)
    return excluded, gaps, missing_context


def _inherited_gaps(gaps: tuple[str, ...]) -> list[dict]:
    result = []
    for gap in gaps:
        try:
            stored = json.loads(gap)
        except ValueError:
            stored = None
        if isinstance(stored, dict) and stored.get("phase") == "evidence_assessment":
            continue
        result.append({"type": "runtime_gap", "detail": gap})
    return result


def _question_units(state: AgentState) -> tuple[str, ...]:
    query = state.request.query.replace("\n补充说明：", "，适用补充：")
    return questions(query)


class GovernedEvidenceEngine:
    """Read-only snapshot checks with optional, independently injected LLMs."""

    def __init__(
        self, repository: SnapshotIndexRepository, *,
        conflict_model: LLMProvider | None = None, verification_model: LLMProvider | None = None,
        formal_sources: frozenset[str] = FORMAL_SOURCES,
        authority_order: tuple[str, ...] = (),
        max_semantic_conflict_calls: int = 4,
        max_auxiliary_input_bytes: int = 24000,
        count_tokens: Callable[[str], int] = approximate_tokens,
        observer: Observer | None = None,
    ) -> None:
        self._repository = repository
        self._formal_sources = frozenset(source.casefold() for source in formal_sources)
        self._authority_order = tuple(source.casefold() for source in authority_order)
        if (len(set(self._authority_order)) != len(self._authority_order)
                or not set(self._authority_order) <= self._formal_sources):
            raise ValueError("authority precedence must list distinct configured formal sources")
        if max_semantic_conflict_calls < 0 or max_auxiliary_input_bytes < 1:
            raise ValueError("invalid evidence model budget")
        self._max_conflict_calls = max_semantic_conflict_calls
        self._count_tokens = count_tokens
        self._observer = observer
        self._secret = token_bytes(32)
        self._conflict_model = (
            StructuredModel(conflict_model, observer, max_auxiliary_input_bytes)
            if conflict_model is not None else None
        )
        self._verification_model = (
            StructuredModel(verification_model, observer, max_auxiliary_input_bytes)
            if verification_model is not None else None
        )

    @property
    def configured_model_origins(self) -> frozenset[ModelOrigin]:
        return frozenset(
            model.provider.origin for model in (self._conflict_model, self._verification_model)
            if model is not None
        )

    def assess(self, *, state: AgentState, session: SessionState) -> EvidenceAssessment:
        started = perf_counter()
        visible, ineligible, duplicates = check_evidence(
            self._repository, self._formal_sources, state, session,
        )
        query = state.request.query
        query_id = state.request.query_id
        units = _question_units(state)
        directives = frozenset(key for key, item in visible.items() if model_directive(item.evidence.content))
        findings = compare_evidence(
            {key: item for key, item in visible.items() if key not in directives},
            model=self._conflict_model, query=query, query_id=query_id,
            max_semantic_calls=self._max_conflict_calls, authority_order=self._authority_order,
        )
        unresolved = tuple(finding for finding in findings if finding.unresolved)
        conflicts = frozenset(key for finding in unresolved for key in finding.left + finding.right)
        resolved = frozenset(key for finding in findings for key in finding.loser)
        excluded, uncertain_scope, missing_scope = _scope_gaps(units, visible, conflicts | resolved | directives)
        pending_intent = (state.intent or "").casefold() == "pending"
        affected = uncertain_scope | missing_scope
        ambiguous_rules = {
            key for key, item in visible.items() if any(relevance(unit, item)[0] for unit in affected)
        }
        blocked = conflicts | resolved | excluded | directives | ambiguous_rules
        if pending_intent:
            blocked |= visible.keys()
        eligible = frozenset(key for key, item in visible.items()
                             if item.evidence.eligibility in RULES and key not in blocked)
        hits = coverage(units, visible, frozenset(blocked), state.resolved_projects)
        missing = []
        for (unit, project), key in hits.items():
            if key is None:
                missing.append({
                    "type": "applicability" if unit in uncertain_scope else
                    "missing_applicability_evidence" if unit in missing_scope else "unsupported_question",
                    "question": unit, "project_id": project,
                })
        unclear_project = (
            not state.resolved_projects and not session.current_project
            and bool(session.identity.allowed_projects) and not eligible
        )
        if unclear_project:
            missing.append({"type": "project_scope"})
        missing.extend(_inherited_gaps(state.missing_information))
        has_coverage = any(key and unit not in uncertain_scope for (unit, _), key in hits.items())
        if unclear_project:
            reason, action = "project_unclear", AgentAction.ASK_CLARIFICATION
        elif conflicts:
            reason, action = "rule_conflict", AgentAction.REQUEST_CONFIRMATION
        elif uncertain_scope:
            reason, action = "applicability_unclear", AgentAction.ASK_CLARIFICATION
        elif not missing:
            reason, action = None, AgentAction.GENERATE_ANSWER
        elif has_coverage:
            reason, action = "partially_supported", AgentAction.GENERATE_ANSWER
        elif historical(state):
            reason, action = "missing_historical_rule", AgentAction.GET_VERSION_HISTORY
        elif any(item.evidence.eligibility == "pending_background" for item in visible.values()):
            reason, action = "pending_confirmation", AgentAction.REQUEST_CONFIRMATION
        else:
            reason, action = "missing_evidence", AgentAction.RETRIEVE_ADDITIONAL_EVIDENCE

        observe(
            self._observer, "evidence.assessment", query_id=query_id,
            candidate_count=len(visible) + ineligible + duplicates, eligible_count=len(eligible),
            duration_ms=(perf_counter() - started) * 1000,
            evidence_by_eligibility={
                kind: sorted(key for key, item in visible.items() if item.evidence.eligibility == kind)
                for kind in ("current_rule", "historical_rule", "historical_background", "pending_background")
            },
            missing_types=[entry["type"] for entry in missing], decision=reason or "sufficient",
            conflict_findings=[(finding.kind, finding.left[0], finding.right[0]) for finding in findings],
        )
        return EvidenceAssessment(
            sufficient=reason is None, eligible_evidence_ids=eligible,
            conflicting_evidence_ids=conflicts,
            missing_information=tuple(_json({"phase": "evidence_assessment", **entry}) for entry in missing),
            uncertainty_reason=_json({
                "type": reason, "conflicts": [_conflict_details(finding) for finding in unresolved],
            }) if reason else None,
            recommended_action=action,
        )

    def build_context(
        self, *, state: AgentState, session: SessionState, assessment: EvidenceAssessment,
        available_tools: frozenset[AgentAction], budget: ContextTokenBudget,
    ) -> ContextPackage:
        visible, _, duplicates = check_evidence(
            self._repository, self._formal_sources, state, session,
        )
        visible = {key: item for key, item in visible.items() if not model_directive(item.evidence.content)}
        conflicts = assessment.conflicting_evidence_ids
        eligible = assessment.eligible_evidence_ids
        if eligible & conflicts or not conflicts <= visible.keys() or not eligible <= {
            key for key, item in visible.items() if item.evidence.eligibility in RULES
        }:
            raise ValueError("assessment refers to ineligible or unbound evidence")
        summary = []
        if conflicts:
            try:
                details = json.loads(assessment.uncertainty_reason or "")["conflicts"]
                summary = [EvidenceConflict(
                    evidence_ids=finding["evidence_ids"],
                    description=_json({key: value for key, value in finding.items()
                                       if key != "evidence_ids"}),
                ) for finding in details]
            except (TypeError, KeyError, ValueError) as exc:
                raise ValueError("invalid conflict assessment") from exc
            if not summary or any(not set(item.evidence_ids) <= conflicts for item in summary):
                raise ValueError("conflict summary is outside assessed evidence")
        hits = coverage(_question_units(state), visible, frozenset(visible.keys() - eligible),
                        state.resolved_projects)
        critical = conflicts | frozenset(key for key in hits.values() if key)
        critical_versions = {visible[key].record.knowledge_id for key in critical}
        # Related retrieved chunks can contain applicability even when their score is low.
        critical |= frozenset(key for key, item in visible.items()
                              if item.record.knowledge_id in critical_versions
                              and not model_directive(item.evidence.content))
        scoped_versions = frozenset(
            visible[key].record.knowledge_id for key in eligible
            if rule_signals((visible[key].record.content,)).conditions
        )
        return make_context(
            secret=self._secret, state=state, session=session, visible=visible, support_ids=eligible,
            critical=critical, conflicting_ids=conflicts, scoped_versions=scoped_versions,
            conflict_summary=tuple(summary),
            missing=assessment.missing_information,
            query_mode="history" if historical(state) else "pending" if (
                (state.intent or "").casefold() == "pending"
            ) else "current",
            available_tools=available_tools,
            budget=budget, count_tokens=self._count_tokens, duplicate_ids=duplicates,
            observer=lambda event, summary: observe(self._observer, event, **summary),
        )

    def answer_messages(self, context: ContextPackage) -> tuple[ChatMessage, ChatMessage]:
        """Render the exact messages counted by the builder."""
        return answer_messages(self._secret, context)

    def generate_answer(
        self, *, context: ContextPackage, provider: LLMProvider, trace_id: str,
    ) -> AgentResponse:
        """Perform one generation call. Runtime owns verification, repair and response release."""
        report = read_report(self._secret, context)
        started = perf_counter()
        result = None
        error = None
        try:
            result = provider.complete(LLMRequest(
                messages=self.answer_messages(context), response_format="json_object", temperature=0,
                max_completion_tokens=context.token_budget.reserved_output_tokens or None,
            ))
            if result.finish_reason == "length":
                raise ModelError(ModelErrorCode.INVALID_RESPONSE)
            output = _GeneratedAnswer.model_validate_json(result.content)
            return AgentResponse(
                **output.model_dump(), trace_id=trace_id, model_origins={result.origin, provider.origin},
            )
        except ValidationError:
            error = ModelErrorCode.INVALID_RESPONSE
            raise ModelError(error) from None
        except ModelError as exc:
            error = exc.code
            raise
        finally:
            observe(
                self._observer, "evidence.answer_model", query_id=report["query_id"],
                duration_ms=(perf_counter() - started) * 1000,
                origin=(result.origin if result else provider.origin).value,
                provider_origin=provider.origin.value, error_code=error,
                token_usage=result.usage.model_dump() if result and result.usage else None,
            )

    def verify(self, *, response: AgentResponse, context: ContextPackage) -> AnswerVerification:
        return self.verify_detailed(response=response, context=context).result

    def verify_detailed(
        self, *, response: AgentResponse, context: ContextPackage,
    ) -> VerificationDetails:
        started = perf_counter()
        try:
            report = read_report(self._secret, context)
        except AccessDenied as exc:
            raise BackendError("answer context provenance is invalid") from exc
        outcome = verify_answer(response, context, report, self._verification_model)
        observe(
            self._observer, "evidence.verification", query_id=report["query_id"],
            duration_ms=(perf_counter() - started) * 1000, status=outcome.result.status.value,
            citations_valid=outcome.result.citations_valid, evidence_eligible=outcome.result.evidence_eligible,
            invalid_citation_count=len(outcome.invalid_citations),
            unsupported_claim_count=len(outcome.result.unsupported_claims),
            conflicting_claim_count=len(outcome.result.conflicting_claims), fact_check=outcome.fact_check,
        )
        return outcome
