"""Run bounded, non-streaming compatibility probes against the configured ModelScope API."""

import argparse
import json
from pathlib import Path
import re
from time import perf_counter, sleep
from typing import Literal

import httpx

from contextguard.contracts import (
    AgentAction, AgentResponse, AgentState, ChatMessage, ContextPackage, LLMRequest,
    ModelError, QueryRequest, UserContext,
)
from contextguard.contracts.common import ContractModel
from contextguard.harness.evidence.conflicts import SemanticConflict, _PROMPT as CONFLICT_PROMPT
from contextguard.harness.evidence.telemetry import StructuredModel
from contextguard.harness.evidence.verification import verify_answer
from contextguard.harness.runtime.model import NativeOpenAICompatibleProvider
from contextguard.harness.runtime.planning import StructuredRuntimePlanner
from contextguard.models import LLMSettings, OpenAICompatibleLLMProvider
from contextguard.models.structured import parse_model_json
from contextguard.retrieval.baselines import BaselineConfig, BaselineRunner, BaselineStrategy
from contextguard.tools.registry import SearchArguments, ToolRegistry

BASE_URL = "https://api-inference.modelscope.cn/v1"
MODEL = "Qwen/Qwen3.5-35B-A3B"
API_BUDGET = 20
TEXT_QUESTION = "请用一句话解释什么是检索增强生成（RAG）。"
TOOL_QUESTION = "请调用 search_knowledge 检索商家增长项目的现行商家补贴申请条件。"
ROOT = Path(__file__).resolve().parents[1]
REASONING_PREFIX = re.compile(r"\A\s*<think>.*?</think>", re.DOTALL | re.IGNORECASE)


def load_settings(path: Path) -> LLMSettings:
    required = {f"CONTEXTGUARD_LLM_{item}" for item in ("BASE_URL", "MODEL", "API_KEY")}
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except (OSError, UnicodeError):
        raise ValueError("environment file missing or unreadable") from None
    values = {}
    for number, line in enumerate(lines, 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        entry = re.fullmatch(r"(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)", line)
        if entry is None:
            raise ValueError(f"invalid environment assignment at line {number}")
        name, value = entry.groups()
        if value.startswith(('"', "'")):
            quote = value[0]
            value, end, tail = value[1:].partition(quote)
            if not end or (tail.strip() and not tail.lstrip().startswith("#")):
                raise ValueError(f"invalid quoted value at line {number}")
        else:
            value = re.split(r"\s+#", value, maxsplit=1)[0].strip()
        if name in required:
            if name in values:
                raise ValueError(f"duplicate environment assignment at line {number}")
            values[name] = value
    if missing := sorted(name for name in required if not values.get(name)):
        raise ValueError(f"missing variables: {', '.join(missing)}")
    settings = LLMSettings.from_env(values)
    if str(settings.base_url).rstrip("/") != BASE_URL or settings.model != MODEL:
        raise ValueError("endpoint or model mismatch")
    return settings.model_copy(update={"max_retries": 0, "timeout_seconds": 60})


def body_summary(response: httpx.Response) -> dict:
    try:
        payload = response.json()
        choice = payload["choices"][0]
        message = choice["message"]
        usage = payload.get("usage")
        detail = usage.get("completion_tokens_details") if isinstance(usage, dict) else None
        return {
            "content_present": "content" in message,
            "content_nonempty": isinstance(message.get("content"), str) and bool(message["content"].strip()),
            "reasoning_content_present": "reasoning_content" in message,
            "reasoning_content_nonempty": bool(message.get("reasoning_content")),
            "tool_calls_present": "tool_calls" in message,
            "tool_call_count": len(message["tool_calls"]) if isinstance(message.get("tool_calls"), list) else 0,
            "finish_reason_present": "finish_reason" in choice,
            "finish_reason": choice.get("finish_reason") if choice.get("finish_reason") in (
                "stop", "length", "tool_calls", "content_filter", "function_call",
            ) else None,
            "usage_present": "usage" in payload,
            "usage": {name: usage[name] for name in ("prompt_tokens", "completion_tokens", "total_tokens")
                      if isinstance(usage, dict) and type(usage.get(name)) is int},
            "reasoning_tokens": detail.get("reasoning_tokens") if isinstance(detail, dict)
            and type(detail.get("reasoning_tokens")) is int else None,
            "returned_model_matches": payload.get("model") == MODEL,
        }
    except (AttributeError, KeyError, IndexError, ValueError, TypeError):
        return {"wire_parseable": False}


class ProbeTransport(httpx.BaseTransport):
    def __init__(self, journal: Path, requests: int = 0):
        self.journal = journal
        self.requests = requests
        self.step = ""
        self.blocked = None
        self.inner = httpx.HTTPTransport(retries=0, trust_env=False)

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        if str(request.url) != BASE_URL + "/chat/completions":
            raise ValueError("unexpected request endpoint")
        body = json.loads(request.content)
        if body.get("model") != MODEL or body.get("stream"):
            raise ValueError("unexpected model or streaming request")
        if self.blocked or self.requests >= API_BUDGET:
            raise ValueError("live request budget or stop condition reached")
        if self.requests:
            sleep(0.5)
        self.requests += 1
        record = {"request_number": self.requests, "probe": self.step}
        start = perf_counter()
        try:
            response = self.inner.handle_request(request)
            response.read()
            record["http_status"] = response.status_code
            if response.is_success:
                record.update(body_summary(response))
            elif response.status_code in {401, 402, 403, 404, 410, 429, 503}:
                self.blocked = f"http_{response.status_code}"
            return response
        except httpx.HTTPError as exc:
            self.blocked = "transport_failure"
            record["error"] = "timeout" if isinstance(exc, httpx.TimeoutException) else "transport"
            raise
        finally:
            record["latency_ms"] = round((perf_counter() - start) * 1000, 1)
            self.record(record)

    def record(self, row: dict) -> None:
        with self.journal.open("a", encoding="utf-8") as out:
            out.write(json.dumps(row, ensure_ascii=False) + "\n")

    def close(self) -> None:
        # The raw transport is shared by the two existing provider interfaces.
        pass


class IntentProbe(ContractModel):
    intent: Literal["current_rule_query"]
    project_id: Literal["merchant_growth"]
    action: Literal["search_knowledge"]


def request(content: str, *, json_mode: bool = False, limit: int = 1024) -> LLMRequest:
    return LLMRequest(
        messages=(ChatMessage(role="user", content=content),), temperature=0,
        max_completion_tokens=limit, response_format="json_object" if json_mode else None,
    )


def final_text(text: str) -> str:
    text = REASONING_PREFIX.sub("", text).strip()
    if not text or re.search(r"</?think\b", text, re.IGNORECASE):
        raise ValueError("final content unavailable")
    return text


def safe_answer(text: str, settings: LLMSettings) -> str | None:
    answer = final_text(text)
    secret = settings.api_key.get_secret_value()
    if secret in answer or re.search(r"\b(?:ms|sk)-[A-Za-z0-9-]{10,}", answer):
        return None
    return answer if len(answer) <= 350 and re.search(r"[\u4e00-\u9fff]", answer) else None


def query() -> QueryRequest:
    return QueryRequest(
        query_id="llm-compatibility-smoke", query=TOOL_QUESTION, as_of="2026-07-15T09:00:00+08:00",
        user_context=UserContext(user_id="synthetic", role="operator", allowed_projects={"merchant_growth"},
                                 current_project="merchant_growth", session_id="llm-smoke"),
    )


def native_round_trip(provider, functions, traffic, *, constrain: bool) -> dict:
    req = request(TOOL_QUESTION)
    body = req.model_dump(mode="json", exclude_none=True)
    body.update(tools=[{"type": "function", "function": f} for f in functions], tool_choice="required")
    if constrain:
        body["tool_choice"] = {"type": "function", "function": {"name": "search_knowledge"}}
        body["parallel_tool_calls"] = False
    raw = provider._send(body).json()["choices"][0]["message"]
    calls = raw.get("tool_calls") or []
    if not calls:
        return {"status": "no_tool_calls"}
    if not constrain and len(calls) != 1:
        return {"status": "multiple_calls"}
    replay = []
    seen = set()
    for call in calls:
        call_id, function = call["id"], call["function"]
        if not isinstance(call_id, str) or not call_id or call_id in seen:
            return {"status": "invalid_or_duplicate_call_id"}
        if call["type"] != "function" or function["name"] != "search_knowledge":
            return {"status": "invalid_tool_call"}
        SearchArguments.model_validate_json(function["arguments"])
        seen.add(call_id)
        replay.append({"id": call_id, "type": "function",
                       "function": {"name": function["name"], "arguments": function["arguments"]}})
    traffic.record({"probe": traffic.step, "status": "valid_calls", "id_count": len(seen)})
    traffic.step = "native_tool_followup"
    tool_results = [{"role": "tool", "tool_call_id": call["id"],
                     "content": "独立联测模拟资料：本模拟规则的补贴申请截止日期为7月20日。"} for call in replay]
    body["messages"] = [*body["messages"], {
        "role": "assistant", "content": None, "tool_calls": replay,
    }, *tool_results]
    body["tool_choice"] = "none"
    response = provider._parse_response(provider._send(body))
    answer = final_text(response.content)
    matches_fixture = "7月20日" in answer or "7 月 20 日" in answer
    return {"status": "passed" if matches_fixture else "tool_result_not_confirmed"}


def verify_smoke(provider):
    context = ContextPackage(
        system_instructions="Use only the synthetic excerpt.", user_query="采购申请由谁签字？",
        token_budget={"max_input_tokens": 3000, "estimated_input_tokens": 100},
        active_evidence=[{
            "evidence_id": "ev-smoke-owner", "knowledge_id": "synthetic-owner", "chunk_id": "synthetic-chunk",
            "content": "采购申请必须由行政主管签字。", "project_id": "merchant_growth", "status": "active",
            "version": "v1", "source_uri": "synthetic:authorization", "retrieval_score": 1,
            "eligibility": "current_rule",
        }],
    )
    response = AgentResponse(
        status="answered", answer="采购申请应由行政主管签署。", trace_id="llm-smoke",
        model_origins=set(), citations=[{"evidence_id": "ev-smoke-owner", "source_uri": "synthetic:authorization"}],
    )
    report = {"support_ids": ["ev-smoke-owner"], "conflicting_ids": [], "project_ids": ["merchant_growth"],
              "query_mode": "current", "as_of": query().as_of.isoformat(), "query_id": "llm-smoke",
              "evidence": {"ev-smoke-owner": {"effective_from": "2026-01-01T00:00:00Z", "effective_to": None}}}
    result = verify_answer(response, context, report, StructuredModel(provider, None))
    return {"status": result.result.status.value, "fact_check": result.fact_check}


def probes(settings: LLMSettings, traffic: ProbeTransport, *, non_thinking: bool = False) -> None:
    with OpenAICompatibleLLMProvider(settings, transport=traffic) as provider, \
            NativeOpenAICompatibleProvider(settings, transport=traffic) as native:
        actions = frozenset({AgentAction.SEARCH_KNOWLEDGE})
        functions = ToolRegistry().functions(actions)
        ask = '请将商家补贴查询分类为 JSON，只使用字段 intent="current_rule_query", project_id="merchant_growth", action="search_knowledge"。'

        def text_probe():
            response = provider.complete(request(TEXT_QUESTION))
            answer = safe_answer(response.content, settings) if response.finish_reason != "length" else None
            return {"status": "passed" if answer else "unverified",
                    "answer": answer}

        def json_probe(wire_json: bool, fence: bool = False):
            prompt = ask + ("请将 JSON 放在单独的 Markdown json 代码块中。" if fence else "")
            content = provider.complete(request(prompt, json_mode=wire_json)).content
            parse_model_json(IntentProbe, content)
            return {"status": "passed", "fenced": content.strip().startswith("```")}

        def thinking_off():
            body = request(TEXT_QUESTION).model_dump(mode="json", exclude_none=True)
            body["chat_template_kwargs"] = {"enable_thinking": False}
            response = provider._parse_response(provider._send(body))
            return {"status": "passed" if safe_answer(response.content, settings) else "unverified"}

        def planner(mode: str):
            context = ContextPackage(
                system_instructions="只提议 search_knowledge。输出 JSON 对象，字段是 action 和 arguments，"
                "arguments 只允许可选的 query 字符串。", available_tools=actions, user_query=TOOL_QUESTION,
                token_budget={"max_input_tokens": 3000, "estimated_input_tokens": 100},
            )
            def complete(req, specs):
                response = native.complete_action(req, functions=specs) if specs else provider.complete(req)
                return response.content
            model = StructuredRuntimePlanner(
                payload={}, functions=functions, native=mode == "native", json_mode=mode == "json",
                max_tokens=1024, complete=complete,
            )
            decision = model.propose(state=AgentState(request=query(), max_steps=2), context=context)
            SearchArguments.model_validate(decision.arguments)
            return {"status": "passed" if decision.action == AgentAction.SEARCH_KNOWLEDGE else "unexpected_action"}

        def conflict():
            result, error = StructuredModel(provider, None).call(
                "evidence.conflict_model", CONFLICT_PROMPT, {
                    "question": "采购申请由谁签字？", "left": ["采购申请仅可由行政主管签字。"],
                    "right": ["采购申请只能由财务主管签字。"], "project_ids": ["merchant_growth"] * 2,
                }, SemanticConflict, query_id="llm-smoke",
            )
            return {"status": result.verdict if result else "failed",
                    "quotes_valid": bool(result and result.left_quote and result.right_quote
                    and result.left_quote in "采购申请仅可由行政主管签字。"
                    and result.right_quote in "采购申请只能由财务主管签字。"), "error": error}

        def direct():
            run = BaselineRunner(provider, config=BaselineConfig()).run(
                query().model_copy(update={"query": TEXT_QUESTION}), strategy=BaselineStrategy.DIRECT, formal=True,
            )
            return {"status": run.status.value, "error": run.error_code, "answer_present": bool(run.answer)}

        plan = [
            ("text", text_probe), ("json_mode", lambda: json_probe(True)),
            ("text_json", lambda: json_probe(False)), ("fenced_json", lambda: json_probe(False, True)),
            ("thinking_off", thinking_off),
            ("native_tool", lambda: native_round_trip(provider, functions, traffic, constrain=False)),
            ("runtime_native", lambda: planner("native")), ("runtime_json", lambda: planner("json")),
            ("runtime_text", lambda: planner("text")), ("evidence_conflict", conflict),
            ("answer_verification", lambda: verify_smoke(provider)), ("direct_baseline", direct),
        ]
        if non_thinking:
            plan = [
                ("text_non_thinking", text_probe),
                ("runtime_json_non_thinking", lambda: planner("json")),
                ("runtime_text_non_thinking", lambda: planner("text")),
                ("evidence_conflict_non_thinking", conflict),
                ("answer_verification_non_thinking", lambda: verify_smoke(provider)),
                ("direct_baseline_non_thinking", direct),
                ("native_tool_constrained", lambda: native_round_trip(provider, functions, traffic, constrain=True)),
            ]
        for label, call in plan:
            if traffic.blocked or traffic.requests >= API_BUDGET:
                break
            traffic.step = label
            try:
                result = call()
            except ModelError as exc:
                result = {"status": "model_error", "error": exc.code.value, "http_status": exc.status_code}
            except (ValueError, AttributeError, KeyError, IndexError, TypeError):
                result = {"status": "validation_failed"}
            traffic.record({"probe": label, **result})


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--resume-non-thinking", action="store_true")
    args = parser.parse_args()
    output = args.output.resolve()
    if output.parent != (ROOT / "results").resolve():
        parser.error("choose a new file directly inside the project results directory")
    try:
        settings = load_settings(ROOT / ".env")
    except ModelError:
        parser.exit(2, "Invalid model settings.\n")
    except ValueError as exc:
        parser.exit(2, str(exc) + "\n")
    try:
        if args.resume_non_thinking:
            if not output.is_file():
                raise ValueError("initial probe output does not exist")
        else:
            output.touch(exist_ok=False)
        lock = output.with_suffix(".lock")
        lock.touch(exist_ok=False)
    except FileExistsError:
        parser.exit(2, "Output or lock already exists.\n")
    except ValueError as exc:
        parser.exit(2, str(exc) + "\n")
    try:
        previous = 0
        if args.resume_non_thinking:
            try:
                rows = [json.loads(line) for line in output.read_text(encoding="utf-8").splitlines()]
                previous = len([row for row in rows if "request_number" in row])
                if not rows or rows[-1] != {"requests": previous, "stop_reason": None} or not 1 <= previous <= 13:
                    raise ValueError
            except (OSError, ValueError, TypeError):
                parser.exit(2, "Initial probe checkpoint cannot be resumed.\n")
            settings = settings.model_copy(update={"chat_template_enable_thinking": False})
        traffic = ProbeTransport(output, previous)
        try:
            probes(settings, traffic, non_thinking=args.resume_non_thinking)
        finally:
            traffic.inner.close()
            traffic.record({"requests": traffic.requests, "stop_reason": traffic.blocked})
    finally:
        lock.unlink()
    print(json.dumps({"requests": traffic.requests, "stop_reason": traffic.blocked}))
    return int(bool(traffic.blocked))


if __name__ == "__main__":
    raise SystemExit(main())
