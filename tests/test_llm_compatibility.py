"""Secret-safe configuration and structured response compatibility checks."""

import json

import httpx
import pytest
from pydantic import ValidationError

from contextguard.contracts import ActionDecision, ChatMessage, LLMRequest, ModelError, ModelErrorCode
from contextguard.models import LLMSettings, OpenAICompatibleLLMProvider
from contextguard.models.structured import parse_model_json
from scripts.llm_compatibility import API_BUDGET, BASE_URL, MODEL, ProbeTransport, load_settings

REQUEST = LLMRequest(messages=(ChatMessage(role="user", content="测试"),))


def settings(**kwargs):
    return LLMSettings(model="local-mock", api_key="local-mock-value", **kwargs)


@pytest.mark.parametrize("text", [
    '{"action":"finish"}', ' ```json\r\n{"action":"finish"}\r\n``` ',
    '```\n{"action":"finish"}\n```',
])
def test_structured_parse_keeps_schema_validation(text):
    assert parse_model_json(ActionDecision, text).action == "finish"


@pytest.mark.parametrize("text", [
    'before\n```json\n{"action":"finish"}\n```',
    '```json\n{"action":"finish"}\n```\nafter',
    '```yaml\n{"action":"finish"}\n```',
    '```json\n{"action":"finish"}\n{}\n```',
    '```json\n{"action":"unexpected"}\n```',
    '```json\n{"action":"finish","unknown":true}\n```',
])
def test_structured_parser_rejects_wrapping_prose_and_invalid_schema(text):
    with pytest.raises(ValidationError):
        parse_model_json(ActionDecision, text)


@pytest.mark.parametrize("line", ["not-an-assignment", 'CONTEXTGUARD_LLM_API_KEY="unterminated-value'])
def test_dotenv_error_never_shows_original_line(tmp_path, capsys, line):
    path = tmp_path / ".env"
    path.write_text("# header\n" + line, encoding="utf-8")
    with pytest.raises(ValueError, match="line 2") as exc:
        load_settings(path)
    assert line not in str(exc.value)
    assert capsys.readouterr() == ("", "")


def test_dotenv_checks_endpoint_before_can_connect(tmp_path):
    path = tmp_path / ".env"
    path.write_text(
        f'CONTEXTGUARD_LLM_BASE_URL="{BASE_URL}" # approved endpoint\n'
        f"CONTEXTGUARD_LLM_MODEL={MODEL}\nCONTEXTGUARD_LLM_API_KEY=local-mock-value\n",
        encoding="utf-8",
    )
    config = load_settings(path)
    assert config.model == MODEL and config.max_retries == 0
    path.write_text(path.read_text(encoding="utf-8").replace(BASE_URL, "https://example.org/v1"), encoding="utf-8")
    with pytest.raises(ValueError, match="endpoint or model mismatch"):
        load_settings(path)
    path.write_text(f"CONTEXTGUARD_LLM_BASE_URL={BASE_URL}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="CONTEXTGUARD_LLM_API_KEY, CONTEXTGUARD_LLM_MODEL"):
        load_settings(path)


def test_configured_non_thinking_uses_final_content_and_optional_usage():
    config = LLMSettings.from_env({
        "CONTEXTGUARD_LLM_MODEL": "local-mock",
        "CONTEXTGUARD_LLM_API_KEY": "local-mock-value",
        "CONTEXTGUARD_LLM_CHAT_TEMPLATE_ENABLE_THINKING": "false",
    })

    def handle(request):
        body = json.loads(request.content)
        assert body["chat_template_kwargs"] == {"enable_thinking": False}
        return httpx.Response(200, json={
            "model": "local-mock", "choices": [{"message": {"content": "结果", "reasoning_content": "ignored"}}],
        })

    with OpenAICompatibleLLMProvider(config, transport=httpx.MockTransport(handle)) as provider:
        response = provider.complete(REQUEST)
    assert response.content == "结果" and response.usage is None


@pytest.mark.parametrize("body", [b"", b'{"choices":', b'{"model":"local-mock","choices":[{"message":{"content":""}}]}'])
def test_empty_or_malformed_wire_response_is_a_safe_model_error(body):
    with OpenAICompatibleLLMProvider(
        settings(), transport=httpx.MockTransport(lambda _: httpx.Response(200, content=body)),
    ) as provider, pytest.raises(ModelError) as result:
        provider.complete(REQUEST)
    assert result.value.code == ModelErrorCode.INVALID_RESPONSE


@pytest.mark.parametrize("status", [429, 503])
def test_persistent_retryable_status_stops_at_configured_limit(status):
    calls = []
    backoff = []

    def handle(request):
        calls.append(request)
        return httpx.Response(status)

    with OpenAICompatibleLLMProvider(
        settings(max_retries=2), transport=httpx.MockTransport(handle), sleeper=backoff.append,
    ) as provider, pytest.raises(ModelError) as result:
        provider.complete(REQUEST)
    assert result.value.code == ModelErrorCode.API_STATUS and result.value.status_code == status
    assert len(calls) == 3 and backoff == [0.25, 0.5]

def test_live_probe_guard_limits_host_model_budget_and_logged_fields(tmp_path, monkeypatch):
    monkeypatch.setattr("scripts.llm_compatibility.sleep", lambda _: None)
    journal = tmp_path / "probe.jsonl"
    transport = ProbeTransport(journal, API_BUDGET - 1)
    transport.inner.close()
    calls = []

    def handle(request):
        calls.append(request)
        return httpx.Response(200, json={
            "model": MODEL,
            "choices": [{"message": {"content": "demo-final", "reasoning_content": "demo-hidden"}}],
        })

    transport.inner = httpx.MockTransport(handle)
    with pytest.raises(ValueError, match="unexpected request endpoint"):
        transport.handle_request(httpx.Request("POST", "https://example.org", json={"model": MODEL}))
    url = BASE_URL + "/chat/completions"
    with pytest.raises(ValueError, match="unexpected model"):
        transport.handle_request(httpx.Request("POST", url, json={"model": "wrong"}))
    valid = httpx.Request("POST", url, json={"model": MODEL}, headers={"Authorization": "Bearer demo-auth"})
    assert transport.handle_request(valid).status_code == 200
    with pytest.raises(ValueError, match="budget"):
        transport.handle_request(valid)
    assert len(calls) == 1
    summary = journal.read_text(encoding="utf-8")
    assert "demo-hidden" not in summary and "demo-final" not in summary and "demo-auth" not in summary
    row = json.loads(summary)
    assert row["request_number"] == API_BUDGET
    assert row["reasoning_content_nonempty"] and not row["usage_present"]
