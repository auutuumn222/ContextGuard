"""Provider-neutral chat request and usage contracts."""

from enum import StrEnum
from typing import Literal

from pydantic import Field, NonNegativeInt, PositiveInt

from .common import ContextGuardError, ContractModel, NonBlank, NonBlankText


class ModelOrigin(StrEnum):
    LIVE = "live"
    FAKE = "fake"


class ChatMessage(ContractModel):
    role: Literal["system", "user", "assistant"]
    content: NonBlankText


class LLMRequest(ContractModel):
    messages: tuple[ChatMessage, ...] = Field(min_length=1)
    temperature: float | None = Field(default=None, ge=0, le=2)
    max_completion_tokens: PositiveInt | None = None
    response_format: Literal["json_object"] | None = None


class TokenUsage(ContractModel):
    prompt_tokens: NonNegativeInt
    completion_tokens: NonNegativeInt
    total_tokens: NonNegativeInt


class LLMResponse(ContractModel):
    content: NonBlankText
    model: NonBlank
    origin: ModelOrigin
    usage: TokenUsage | None = None
    finish_reason: NonBlank | None = None


class ModelErrorCode(StrEnum):
    CONFIGURATION = "configuration"
    TIMEOUT = "timeout"
    TRANSPORT = "transport"
    API_STATUS = "api_status"
    INVALID_RESPONSE = "invalid_response"
    FAKE_EXHAUSTED = "fake_exhausted"
    REQUEST_BUDGET = "request_budget_exhausted"


class ModelError(ContextGuardError):
    """Stable diagnostic fields without request or response data."""

    def __init__(self, code: ModelErrorCode, *, status_code: int | None = None) -> None:
        self.code = code
        self.status_code = status_code
        message = f"LLM failure ({code})"
        if status_code is not None:
            message += f", HTTP {status_code}"
        super().__init__(message)
