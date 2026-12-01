import json

import httpx
import pytest

from contextguard.contracts import ChatMessage, LLMRequest, ModelError, ModelErrorCode, ModelOrigin
from contextguard.models import FakeLLMProvider, LLMSettings, OpenAICompatibleLLMProvider

REQUEST = LLMRequest(messages=(ChatMessage(role="user", content="  优先保留格式\n"),))
TEST_KEY = "dummy-unit-test-key"


def test_fake_runs_offline_in_order():
    provider = FakeLLMProvider(["答案一", "答案二"])
    first = provider.complete(REQUEST)
    assert first.content == "答案一"
    assert first.origin is provider.origin is ModelOrigin.FAKE
    assert provider.complete(REQUEST).content == "答案二"
    with pytest.raises(ModelError) as exc:
        provider.complete(REQUEST)
    assert exc.value.code is ModelErrorCode.FAKE_EXHAUSTED


def test_openai_compatible_retry_and_mapping():
    responses = iter([429, 503, 200])
    delays = []

    def handle(request):
        assert str(request.url) == "https://example.org/custom/v1/chat/completions"
        assert request.headers["Authorization"] == f"Bearer {TEST_KEY}"
        assert json.loads(request.content) == {
            "model": "test-model", "messages": [{"role": "user", "content": REQUEST.messages[0].content}],
        }
        status = next(responses)
        return httpx.Response(status, json={
            "model": "test-model", "choices": [{"message": {"content": "结果"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 4, "total_tokens": 14},
        })

    settings = LLMSettings.from_env({
        "CONTEXTGUARD_LLM_BASE_URL": "https://example.org/custom/v1/",
        "CONTEXTGUARD_LLM_MODEL": "test-model", "CONTEXTGUARD_LLM_API_KEY": TEST_KEY,
    })
    assert TEST_KEY not in repr(settings) and "api_key" not in settings.model_dump()
    with OpenAICompatibleLLMProvider(settings, transport=httpx.MockTransport(handle), sleeper=delays.append) as provider:
        result = provider.complete(REQUEST)
    assert result.origin is ModelOrigin.LIVE
    assert result.content == "结果"
    assert result.usage is not None and result.usage.total_tokens == 14
    assert delays == [0.25, 0.5]


@pytest.mark.parametrize("status,payload,code", [
    (401, {"error": TEST_KEY}, ModelErrorCode.API_STATUS),
    (307, {"error": TEST_KEY}, ModelErrorCode.API_STATUS),
    (200, {"choices": [TEST_KEY]}, ModelErrorCode.INVALID_RESPONSE),
])
def test_adapter_errors_are_safe_and_do_not_retry(status, payload, code):
    delays = []

    def handle(request):
        return httpx.Response(status, headers={"Location": "https://example.org/elsewhere"}, json=payload)

    with OpenAICompatibleLLMProvider(
        LLMSettings(model="test-model", api_key=TEST_KEY),
        transport=httpx.MockTransport(handle), sleeper=delays.append,
    ) as provider, pytest.raises(ModelError) as exc:
        provider.complete(REQUEST)
    assert exc.value.code is code
    assert TEST_KEY not in str(exc.value)
    assert exc.value.__context__ is None
    assert delays == []


def test_timeout_is_forwarded_and_retries_are_bounded():
    attempts = []

    def handle(request):
        attempts.append(request.extensions["timeout"])
        raise httpx.ReadTimeout(TEST_KEY, request=request)

    settings = LLMSettings(
        model="test-model", api_key=TEST_KEY, timeout_seconds=1.5, max_retries=1,
    )
    with OpenAICompatibleLLMProvider(
        settings, transport=httpx.MockTransport(handle), sleeper=lambda delay: None,
    ) as provider, pytest.raises(ModelError) as exc:
        provider.complete(REQUEST)
    assert exc.value.code is ModelErrorCode.TIMEOUT
    assert exc.value.__context__ is None
    assert [time["read"] for time in attempts] == [1.5, 1.5]


def test_missing_key_requires_explicit_configuration():
    with pytest.raises(ModelError) as exc:
        LLMSettings.from_env({"CONTEXTGUARD_LLM_MODEL": "test-model"})
    assert exc.value.code is ModelErrorCode.CONFIGURATION


def test_json_mode_and_native_probe_wire_contract():
    def handle(request):
        body = json.loads(request.content)
        if "tools" in body:
            assert body["tool_choice"]["function"]["name"] == "probe_echo"
            message = {"tool_calls": [{
                "type": "function", "function": {
                    "name": "probe_echo", "arguments": json.dumps({"text": "好"}),
                },
            }]}
        else:
            assert body["response_format"] == {"type": "json_object"}
            message = {"content": '{"action":"finish"}'}
        return httpx.Response(200, json={"model": "test-model", "choices": [{"message": message}]})

    with OpenAICompatibleLLMProvider(
        LLMSettings(model="test-model", api_key=TEST_KEY), transport=httpx.MockTransport(handle),
    ) as provider:
        assert provider.complete(REQUEST.model_copy(update={"response_format": "json_object"})).content
        assert provider.probe_native_tool_call()


def test_transport_attempt_gate_applies_to_retry():
    from contextguard.application import RequestQuota

    quota = RequestQuota(1)
    attempts = []

    def unavailable(request):
        attempts.append(request)
        return httpx.Response(503)

    with OpenAICompatibleLLMProvider(
        LLMSettings(model="test-model", api_key=TEST_KEY),
        transport=httpx.MockTransport(unavailable), request_gate=quota.charge,
        sleeper=lambda _: None,
    ) as provider, pytest.raises(ModelError) as exc:
        provider.complete(REQUEST)
    assert exc.value.code == ModelErrorCode.REQUEST_BUDGET
    assert len(attempts) == quota.used == 1
