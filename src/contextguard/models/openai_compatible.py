"""Synchronous OpenAI-compatible text completions with bounded retries."""

from collections.abc import Callable
from time import sleep
from typing import Self

import httpx
from contextguard.contracts import (
    LLMRequest, LLMResponse, ModelError, ModelErrorCode, ModelOrigin, TokenUsage,
)

from .settings import LLMSettings

_RETRY_STATUS = {408, 429, 500, 502, 503, 504}


class OpenAICompatibleLLMProvider:
    origin = ModelOrigin.LIVE

    def __init__(
        self, settings: LLMSettings, *, transport: httpx.BaseTransport | None = None,
        sleeper: Callable[[float], None] = sleep,
    ) -> None:
        self._settings = settings
        self._endpoint = f"{str(settings.base_url).rstrip('/')}/chat/completions"
        self._sleep = sleeper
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
        body["model"] = self._settings.model
        for attempt in range(self._settings.max_retries + 1):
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
                    return self._parse_response(response)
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
            return LLMResponse(
                content=choice["message"]["content"],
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
