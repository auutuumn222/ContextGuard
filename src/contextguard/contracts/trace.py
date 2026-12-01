"""Structured operational summaries suitable for JSONL trace storage."""

from enum import StrEnum
from typing import Annotated

from pydantic import Field, NonNegativeInt, StringConstraints

from .agent import AgentStatus, ResponseStatus
from .common import ContractModel, Timestamp
from .model_io import ModelErrorCode, ModelOrigin, TokenUsage

TraceLabel = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9_:.\-]{1,128}$")]


class TraceEventType(StrEnum):
    TOOL_CALL = "tool_call"
    RETRIEVAL = "retrieval"
    STATE_TRANSITION = "state_transition"
    MODEL_CALL = "model_call"
    ERROR = "error"


class TraceErrorCode(StrEnum):
    ACCESS_DENIED = "access_denied"
    BACKEND = "backend"
    INVALID_INPUT = "invalid_input"
    NOT_FOUND = "not_found"
    WRITE_CONFLICT = "write_conflict"


class TraceSummary(ContractModel):
    tool_name: TraceLabel | None = None
    project_count: NonNegativeInt | None = None
    item_count: NonNegativeInt | None = None
    evidence_ids: tuple[TraceLabel, ...] = ()
    status: AgentStatus | ResponseStatus | None = None


class TraceMetadata(ContractModel):
    token_usage: TokenUsage | None = None
    model_origin: ModelOrigin | None = None
    error_code: TraceErrorCode | ModelErrorCode | None = None
    http_status: int | None = Field(default=None, ge=100, le=599)


class TraceEvent(ContractModel):
    trace_id: TraceLabel
    step_id: TraceLabel
    event_type: TraceEventType
    timestamp: Timestamp
    duration_ms: float | None = Field(default=None, ge=0)
    input_summary: TraceSummary = TraceSummary()
    output_summary: TraceSummary = TraceSummary()
    metadata: TraceMetadata = TraceMetadata()
