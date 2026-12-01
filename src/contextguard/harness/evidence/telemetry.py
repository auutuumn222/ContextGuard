"""Auditable summaries with no prompt, document, or response payloads."""

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from time import perf_counter
from typing import TypeVar

from pydantic import ValidationError

from contextguard.contracts import ChatMessage, LLMProvider, LLMRequest, ModelError
from contextguard.contracts.common import ContractModel
from contextguard.models.structured import parse_model_json

LOGGER = logging.getLogger(__name__)
Observer = Callable[[str, dict], None]
ModelResult = TypeVar("ModelResult", bound=ContractModel)


def observe(sink: Observer | None, event: str, **summary: object) -> None:
    LOGGER.info(event, extra={"evidence_summary": summary})
    if sink is not None:
        sink(event, summary)


@dataclass(frozen=True, slots=True)
class StructuredModel:
    provider: LLMProvider
    observer: Observer | None
    max_input_bytes: int = 24000
    max_completion_tokens: int = 700

    def call(
        self, event: str, instructions: str, payload: dict, schema: type[ModelResult],
        *, query_id: str,
    ) -> tuple[ModelResult | None, str | None]:
        started = perf_counter()
        data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        if len(instructions.encode()) + len(data.encode()) > self.max_input_bytes:
            return None, "model_input_budget"
        response = None
        error = None
        result = None
        try:
            response = self.provider.complete(LLMRequest(
                messages=(ChatMessage(role="system", content=instructions),
                          ChatMessage(role="user", content=data)),
                response_format="json_object", temperature=0,
                max_completion_tokens=self.max_completion_tokens,
            ))
            if response.finish_reason == "length":
                error = "truncated_output"
            else:
                result = parse_model_json(schema, response.content)
        except ModelError as exc:
            error = exc.code.value
        except ValidationError:
            error = "invalid_structured_output"
        observe(
            self.observer, event, query_id=query_id, duration_ms=(perf_counter() - started) * 1000,
            origin=(response.origin if response else self.provider.origin).value,
            provider_origin=self.provider.origin.value, error_code=error,
            token_usage=response.usage.model_dump() if response and response.usage else None,
        )
        return result, error
