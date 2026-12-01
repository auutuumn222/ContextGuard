"""Explicit environment configuration for live chat completions."""

import os
from collections.abc import Mapping
from typing import Annotated, Self

from pydantic import Field, HttpUrl, SecretStr, ValidationError, model_validator

from contextguard.contracts import ModelError, ModelErrorCode
from contextguard.contracts.common import ContractModel, NonBlank


class LLMSettings(ContractModel):
    base_url: HttpUrl = Field(default="https://api.openai.com/v1", validate_default=True)
    model: NonBlank
    api_key: SecretStr = Field(exclude=True)
    timeout_seconds: Annotated[float, Field(gt=0, le=300)] = 30
    max_retries: Annotated[int, Field(ge=0, le=5)] = 2
    chat_template_enable_thinking: bool | None = None

    @model_validator(mode="after")
    def validate_endpoint_and_key(self) -> Self:
        key = self.api_key.get_secret_value()
        if not key or any(not 33 <= ord(char) <= 126 for char in key):
            raise ValueError("api_key must contain visible ASCII characters")
        url = self.base_url
        if any(part is not None for part in (url.username, url.password, url.query, url.fragment)):
            raise ValueError("base_url cannot contain credentials, query or fragment")
        if url.scheme != "https" and url.host not in {"localhost", "127.0.0.1", "[::1]"}:
            raise ValueError("remote model endpoints require HTTPS")
        return self

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Self:
        source = os.environ if env is None else env
        fields = {
            field: source[key]
            for field in cls.model_fields
            if (key := f"CONTEXTGUARD_LLM_{field.upper()}") in source
        }
        try:
            return cls.model_validate(fields)
        except ValidationError:
            pass
        raise ModelError(ModelErrorCode.CONFIGURATION)
