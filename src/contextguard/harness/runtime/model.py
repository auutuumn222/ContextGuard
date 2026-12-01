"""Provider integration for native tool actions and structured text decisions."""

import json
from typing import Literal, Protocol

from contextguard.contracts import (
    ActionDecision, LLMProvider, LLMRequest, LLMResponse, ModelError, ModelErrorCode, TokenUsage,
)
from contextguard.models.openai_compatible import OpenAICompatibleLLMProvider

ActionMode = Literal["auto", "native", "json", "text"]


class NativeActionProvider(LLMProvider, Protocol):
    def complete_action(self, request: LLMRequest, *, functions: tuple[dict, ...]) -> LLMResponse:
        """Return a single tool call represented as ActionDecision JSON with original usage."""
        ...


class NativeOpenAICompatibleProvider(OpenAICompatibleLLMProvider):
    """Reuse configured transport, bounded retries and settings for native actions."""

    def complete_action(self, request: LLMRequest, *, functions: tuple[dict, ...]) -> LLMResponse:
        body = request.model_dump(mode="json", exclude_none=True, exclude={"response_format"})
        body["tools"] = [{"type": "function", "function": spec} for spec in functions]
        body["tool_choice"] = "required"
        response = self._send(body)
        try:
            payload = response.json()
            choice = payload["choices"][0]
            calls = choice["message"].get("tool_calls") or []
            content = "{}"
            if len(calls) == 1:
                try:
                    call, = calls
                    if call["type"] == "function":
                        function = call["function"]
                        content = ActionDecision(
                            action=function["name"], arguments=json.loads(function["arguments"]),
                        ).model_dump_json()
                except (KeyError, TypeError, ValueError):
                    pass
            usage = payload.get("usage")
            return LLMResponse(
                content=content, model=payload["model"], origin=self.origin,
                usage=TokenUsage(**{field: usage[field] for field in TokenUsage.model_fields}) if usage is not None else None,
                finish_reason=choice.get("finish_reason"),
            )
        except (AttributeError, IndexError, KeyError, TypeError, ValueError):
            raise ModelError(ModelErrorCode.INVALID_RESPONSE) from None
