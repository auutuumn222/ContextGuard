import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from pydantic import ValidationError

from contextguard.contracts import BackendError, TraceEvent
from contextguard.observability import JSONLTraceRecorder


def event(step):
    return TraceEvent(
        trace_id="trace-1", step_id=f"s{step}", event_type="tool_call",
        timestamp="2026-07-18T08:00:00+08:00", duration_ms=4.25,
        input_summary={"tool_name": "retrieve", "project_count": 1},
        output_summary={"evidence_ids": ["ev-1"], "item_count": 1, "status": "running"},
        metadata={"token_usage": {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12}},
    )


def test_jsonl_is_real_appendable_and_readable(tmp_path):
    path = tmp_path / "nested" / "trace.jsonl"
    writer = JSONLTraceRecorder(path)
    assert list(writer.read()) == []
    writer.record(event(1))
    writer.record(event(2))
    lines = path.read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["step_id"] for line in lines] == ["s1", "s2"]
    assert list(JSONLTraceRecorder(path).read()) == [event(1), event(2)]


def test_shared_recorder_serializes_thread_writes(tmp_path):
    writer = JSONLTraceRecorder(tmp_path / "threaded.jsonl")
    expected = [event(n) for n in range(20)]
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(writer.record, expected))
    assert sorted(writer.read(), key=lambda item: item.step_id) == sorted(
        expected, key=lambda item: item.step_id
    )


def test_trace_reports_corruption_without_disclosing_data(tmp_path):
    path = tmp_path / "trace.jsonl"
    path.write_bytes(b"partial-sensitive-data")
    with pytest.raises(BackendError, match="invalid trace event at line 1") as exc:
        list(JSONLTraceRecorder(path).read())
    assert "partial-sensitive-data" not in str(exc.value)


def test_trace_schema_rejects_raw_payloads():
    payload = event(1).model_dump()
    payload["input_summary"]["prompt"] = "sensitive text"
    with pytest.raises(ValidationError, match="extra"):
        TraceEvent.model_validate(payload)
