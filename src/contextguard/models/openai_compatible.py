"""Synchronous OpenAI-compatible text completions with bounded retries."""

from collections.abc import Callable
from time import sleep
from typing import Self

from json import loads
import re

import httpx
from contextguard.contracts import (
    LLMRequest, LLMResponse, ModelError, ModelErrorCode, ModelOrigin, TokenUsage,
)

from .settings import LLMSettings

_RETRY_STATUS = {408, 429, 500, 502, 503, 504}
_THINK = re.compile(r"\A\s*<think>.*?</think>\s*", re.I | re.S)


class OpenAICompatibleLLMProvider:
    origin = ModelOrigin.LIVE

    def __init__(
        self, settings: LLMSettings, *, transport: httpx.BaseTransport | None = None,
        sleeper: Callable[[float], None] = sleep, request_gate: Callable[[], None] | None = None,
    ) -> None:
        self._settings = settings
        self._endpoint = f"{str(settings.base_url).rstrip('/')}/chat/completions"
        self._sleep = sleeper
        self._request_gate = request_gate
        auth = f"Bearer {settings.api_key.get_secret_value()}"
        self._client = httpx.Client(
            headers={"Authorization": auth},
            timeout=settings.timeout_seconds,
            transport=transport,
            follow_redirects=False,
        )

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()

    def complete(self, request: LLMRequest) -> LLMResponse:
        body = request.model_dump(mode="json", exclude_none=True)
        if request.response_format is not None:
            body["response_format"] = {"type": request.response_format}
        return self._parse_response(self._send(body))

    def probe_native_tool_call(self) -> bool:
        """Ask for a harmless echo tool call and validate its wire format without executing it."""
        body = {
            "messages": [{"role": "user", "content": "请调用 probe_echo，参数 text 为 好。"}],
            "tools": [{
                "type": "function",
                "function": {
                    "name": "probe_echo",
                    "parameters": {
                        "type": "object", "properties": {"text": {"type": "string"}},
                        "required": ["text"], "additionalProperties": False,
                    },
                },
            }],
            "tool_choice": {"type": "function", "function": {"name": "probe_echo"}},
        }
        response = self._send(body)
        try:
            calls = response.json()["choices"][0]["message"].get("tool_calls") or []
            return any(
                call["type"] == "function" and call["function"]["name"] == "probe_echo"
                and loads(call["function"]["arguments"]) == {"text": "好"}
                for call in calls
            )
        except (AttributeError, IndexError, KeyError, TypeError, ValueError):
            return False

    def _send(self, body: dict) -> httpx.Response:
        body["model"] = self._settings.model
        if (enable_thinking := self._settings.chat_template_enable_thinking) is not None:
            body["chat_template_kwargs"] = {"enable_thinking": enable_thinking}
        for attempt in range(self._settings.max_retries + 1):
            if self._request_gate is not None:
                self._request_gate()
            try:
                response = self._client.post(self._endpoint, json=body)
            except httpx.TimeoutException:
                error = ModelError(ModelErrorCode.TIMEOUT)
                retryable = True
            except httpx.HTTPError as exc:
                error = ModelError(ModelErrorCode.TRANSPORT)
                retryable = isinstance(exc, (httpx.NetworkError, httpx.RemoteProtocolError))
            else:
                if response.is_success:
                    return response
                error = ModelError(ModelErrorCode.API_STATUS, status_code=response.status_code)
                retryable = response.status_code in _RETRY_STATUS
            if not retryable or attempt == self._settings.max_retries:
                raise error
            self._sleep(min(0.25 * 2**attempt, 2.0))
        raise AssertionError("retry loop must return or raise")

    def _parse_response(self, response: httpx.Response) -> LLMResponse:
        try:
            payload = response.json()
            choice = payload["choices"][0]
            usage = payload.get("usage")
            content = _THINK.sub("", choice["message"]["content"])
            if re.search(r"</?think\b", content, re.I):
                raise ValueError("unexpected reasoning markup")
            return LLMResponse(
                content=content,
                model=payload["model"],
                origin=self.origin,
                finish_reason=choice.get("finish_reason"),
                usage=(
                    TokenUsage(
                        prompt_tokens=usage["prompt_tokens"],
                        completion_tokens=usage["completion_tokens"],
                        total_tokens=usage["total_tokens"],
                    )
                    if usage is not None else None
                ),
            )
        except (AttributeError, IndexError, KeyError, TypeError, ValueError):
            pass
        raise ModelError(ModelErrorCode.INVALID_RESPONSE)
