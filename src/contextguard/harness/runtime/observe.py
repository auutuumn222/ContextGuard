"""Trace projection containing reviewed labels, counts and visible evidence IDs."""

import re
from datetime import UTC, datetime

from contextguard.contracts import (
    ModelOrigin, TokenUsage, TraceErrorCode, TraceEvent, TraceEventType, TraceMetadata,
    TraceRecorder, TraceSummary,
)
from contextguard.contracts.model_io import ModelErrorCode

_LABEL = re.compile(r"[a-zA-Z0-9_:.\-]{1,128}")


class TurnTrace:
    def __init__(self, recorder: TraceRecorder, trace_id: str) -> None:
        self.recorder = recorder
        self.trace_id = trace_id
        self.sequence = 0

    def emit(
        self, kind: TraceEventType, label: str, *, tool: str | None = None,
        duration: float | None = None, projects: int | None = None, items: int | None = None,
        evidence_ids: tuple[str, ...] = (), status=None, input_items: int | None = None,
        error: TraceErrorCode | ModelErrorCode | None = None, origin: ModelOrigin | None = None,
        usage: TokenUsage | None = None,
        http_status: int | None = None,
    ) -> None:
        self.sequence += 1
        self.recorder.record(TraceEvent(
            trace_id=self.trace_id,
            step_id=f"{self.sequence}:{label}",
            event_type=kind,
            timestamp=datetime.now(UTC),
            duration_ms=duration,
            input_summary=TraceSummary(tool_name=tool, item_count=input_items),
            output_summary=TraceSummary(
                tool_name=tool, project_count=projects, item_count=items, status=status,
                evidence_ids=tuple(item for item in evidence_ids if _LABEL.fullmatch(item)),
            ),
            metadata=TraceMetadata(error_code=error, model_origin=origin, token_usage=usage, http_status=http_status),
        ))
