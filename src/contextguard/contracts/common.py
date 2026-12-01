"""Shared validation and safe error categories."""

import re
from datetime import UTC, datetime
from typing import Annotated

from pydantic import (
    AfterValidator, AwareDatetime, BaseModel, BeforeValidator, ConfigDict, StringConstraints,
)

_TIMESTAMP_PATTERN = re.compile(
    r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})"
)


def _require_explicit_offset(value: object) -> object:
    if isinstance(value, datetime):
        return value
    if isinstance(value, str) and _TIMESTAMP_PATTERN.fullmatch(value):
        return value
    raise ValueError("timestamp requires an explicit UTC offset")


def _to_utc(value: datetime) -> datetime:
    return value.astimezone(UTC)


Timestamp = Annotated[
    AwareDatetime, BeforeValidator(_require_explicit_offset), AfterValidator(_to_utc)
]
NonBlank = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


def _require_text(value: str) -> str:
    if not value.strip():
        raise ValueError("text must contain non-whitespace characters")
    return value


NonBlankText = Annotated[str, AfterValidator(_require_text)]


class ContractModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, allow_inf_nan=False, hide_input_in_errors=True
    )


class ContextGuardError(Exception):
    """Base error. Messages crossing a trust boundary must be safe to disclose."""


class AccessDenied(ContextGuardError):
    """The caller lacks access to the requested scope."""


class RecordNotFound(ContextGuardError):
    """The requested resource is unavailable to the caller."""


class WriteConflict(ContextGuardError):
    """The expected version or workflow state has changed."""


class BackendError(ContextGuardError):
    """An operational failure prevented the operation from completing."""
