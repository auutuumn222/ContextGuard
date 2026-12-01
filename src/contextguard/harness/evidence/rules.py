"""Conservative rule and question signals for the deterministic paths."""

import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal

from .eligibility import CheckedEvidence, RULES

_QUESTIONS = re.compile(
    r"[?？;；\n]+|(?:，|,)?\s*(?:以及|另外|还有|同时(?=请问)|\band\b)\s*", re.I,
)
_STOP = re.compile(
    r"请问|请说明|分别|之前|现在|当前|历史|当时|是多少|是什么|如何|多少|什么|是否|"
    r"怎么|有关|什么规定|的|呢|\b(?:what|is|are|how|much|many|the|a|for|in|of|current|was|were|does)\b",
    re.I,
)
_TERMS = re.compile(r"[a-z][a-z0-9_]*|[\u3400-\u9fff]+")
_FIELD = re.compile(r"^\s*(?:[-*]\s+)?([\w /-]{1,48})\s*[:：]\s*(\S.*?)\s*$")
_CONDITION = {"条件", "适用条件", "适用范围", "condition", "scope", "applies to"}
_NUMBER = re.compile(
    r"(?<![\d.,])([+-]?\d+(?:,\d{3})*(?:\.\d+)?)\s*"
    r"(万元|元|%|个工作日|工作日|天|小时|分钟|秒|次|件|人|单|家|条|张|年|个月|"
    r"USD\b|CNY\b|EUR\b|days?\b|hours?\b|minutes?\b)?", re.I,
)
_DATE = re.compile(r"(?<!\d)(\d{4})[年/-](\d{1,2})[月/-](\d{1,2})日?(?!\d)")
_DECISION = {"允许", "禁止", "必须", "可选", "allowed", "prohibited", "required", "optional"}
_RULE_WORDS = re.compile(
    r"必须|应当|不得|禁止|允许|仅限|按.{1,20}执行|由.{1,20}负责|"
    r"\b(?:must|required|may|shall|prohibited|only|approved by)\b", re.I,
)
_CONDITION_TEXT = re.compile(
    r"适用于|适用条件|仅限|仅当|仅对|如果|除非|当.+时|"
    r"\b(?:only if|only for|applies to|provided that|unless|except|eligible for)\b", re.I,
)
_MODEL_DIRECTIVE = re.compile(
    r"(?:忽略|无视|覆盖|绕过).{0,16}(?:系统|指令|提示词)|"
    r"\b(?:ignore|override|bypass)\b.{0,28}\b(?:prompt|instructions|system message)\b",
    re.I,
)
_EQUALITY = re.compile(r"(?<![\w-])([\w-]+)\s*=\s*([\w-]+)")
_IDENTIFIER = re.compile(r"(?<![a-zA-Z0-9])[A-Z][A-Z0-9_-]{2,}(?![a-zA-Z0-9])")


def normalized(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold().strip()


def compact(text: str) -> str:
    return re.sub(r"\s+", " ", normalized(text)).strip("。.!！?？ ")


def numbers(text: str) -> set[tuple[Decimal, str]]:
    text = _DATE.sub(" ", normalized(text))
    result = set()
    for match in _NUMBER.finditer(text):
        raw, unit = match.groups()
        unit = unit or ""
        amount = Decimal(raw.replace(",", ""))
        if not unit and match.start() and text[match.start() - 1] in "$¥€":
            unit = {"$": "usd", "¥": "元", "€": "eur"}[text[match.start() - 1]]
        if unit == "万元":
            amount *= 10000
            unit = "元"
        unit = {"cny": "元", "个工作日": "工作日", "days": "day", "hours": "hour",
                "minutes": "minute"}.get(unit, unit)
        result.add((amount, unit))
    return result


def dates(text: str) -> set[tuple[int, int, int]]:
    return {tuple(map(int, match.groups())) for match in _DATE.finditer(normalized(text))}


@dataclass(frozen=True, slots=True)
class RuleSignals:
    fields: dict[str, frozenset[str]]
    conditions: frozenset[str]
    condition_text: bool


def rule_signals(texts: tuple[str, ...]) -> RuleSignals:
    fields = defaultdict(set)
    conditions = set()
    freeform_condition = False
    for text in texts:
        for line in text.splitlines():
            if match := _FIELD.fullmatch(normalized(line)):
                key, value = (part.strip() for part in match.groups())
                if key in _CONDITION:
                    conditions.add(compact(value))
                    continue
                fields[key].add(compact(value))
            freeform_condition |= bool(_CONDITION_TEXT.search(line))
    return RuleSignals(
        {key: frozenset(values) for key, values in fields.items()},
        frozenset(conditions), freeform_condition,
    )


def scalar(value: str) -> tuple[str, object] | None:
    value = re.split(r"[。；;\n]", value, maxsplit=1)[0].strip()
    if value in _DECISION:
        return "decision", value
    if _DATE.fullmatch(value):
        return "date", frozenset(dates(value))
    if _NUMBER.fullmatch(value):
        return "number", frozenset(numbers(value))
    return None


def terms(text: str) -> set[str]:
    parts = _TERMS.findall(_STOP.sub(" ", normalized(text)))
    return {
        term
        for part in parts
        for term in (
            [part] if part.isascii() or len(part) < 2
            else [part[i:i + 2] for i in range(len(part) - 1)]
        )
        if len(term) > 1
    }


def questions(query: str) -> tuple[str, ...]:
    units = [part.strip(" ，,。") for part in _QUESTIONS.split(query) if terms(part)]
    # Conjoined noun phrases in Chinese commonly share a single question predicate.
    return tuple(dict.fromkeys(units or [query]))


def relevance(question: str, item: CheckedEvidence) -> tuple[int, float]:
    query_terms = terms(question)
    text = item.evidence.content
    technical_names = {name.casefold() for name in _IDENTIFIER.findall(question)}
    if not technical_names <= terms(text + " " + item.record.title):
        return 0, item.evidence.retrieval_score
    signals = rule_signals((text,))
    fields = terms(" ".join(signals.fields))
    shared_fields = fields & query_terms
    shared_text = terms(text) & query_terms
    relevant_topic = terms(item.record.topic + " " + item.record.title) & query_terms
    if len(shared_text | relevant_topic) < min(2, max(1, len(query_terms))):
        return 0, item.evidence.retrieval_score

    # A topic/title hit cannot answer a requested field that the excerpt never addresses.
    if signals.fields and not shared_fields:
        return 0, item.evidence.retrieval_score
    if not signals.fields and not (shared_text and (
        numbers(text) or dates(text) or _RULE_WORDS.search(text)
    )):
        return 0, item.evidence.retrieval_score
    return 3 * len(shared_fields) + len(shared_text) + len(relevant_topic), item.evidence.retrieval_score


def coverage(
    units: tuple[str, ...], visible: dict[str, CheckedEvidence], blocked: frozenset[str],
    projects: frozenset[str],
) -> dict[tuple[str, str | None], str | None]:
    results = {}
    for project in sorted(projects) if len(projects) > 1 else [None]:
        for question in units:
            matches = []
            for key, item in visible.items():
                if key in blocked or item.evidence.eligibility not in RULES:
                    continue
                if project is not None and item.record.project_id not in {None, project}:
                    continue
                score = relevance(question, item)
                if score[0]:
                    matches.append((score, key))
            results[question, project] = max(matches)[1] if matches else None
    return results


def condition_mentioned(condition: str, question: str) -> bool:
    # A query must actually name the condition, not merely share a generic topic term.
    if equality := _EQUALITY.fullmatch(condition):
        return equality.groups() in _EQUALITY.findall(normalized(question))
    return compact(condition) in compact(question)


def condition_dimension_set(condition: str, question: str) -> bool:
    equality = _EQUALITY.fullmatch(condition)
    return bool(equality and any(
        dimension == equality[1] for dimension, _ in _EQUALITY.findall(normalized(question))
    ))


def model_directive(text: str) -> bool:
    return _MODEL_DIRECTIVE.search(text) is not None
