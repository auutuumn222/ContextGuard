import json
import sqlite3

import pytest

from contextguard.contracts import AccessDenied, IngestionRequest, UserContext, WriteConflict
from contextguard.knowledge import (
    DocumentIngestionService,
    SQLiteKnowledgeRepository,
    parse_document,
)

TIME = "2026-01-01T00:00:00Z"
NEXT = "2026-02-01T00:00:00Z"
PROJECT = "merchant_growth"
META = {
    "scope": "project",
    "project_id": PROJECT,
    "title": "Refund rules",
    "topic": "refund",
    "version": "v1",
    "source_type": "handbook",
    "source_uri": "https://example.test/refunds",
    "authority_level": 2,
    "allowed_roles": ["member"],
    "status": "active",
    "effective_from": TIME,
}


def identity(role="admin", projects=(PROJECT,)):
    return UserContext(user_id="u1", role=role, allowed_projects=projects, session_id="s1")


def json_doc(path, **changes):
    path.write_text(json.dumps(dict(META, content="First paragraph\n\nSecond paragraph", **changes)),
                    encoding="utf-8")
    return path


@pytest.fixture
def store(tmp_path):
    repo = SQLiteKnowledgeRepository(tmp_path / "knowledge.sqlite")
    return repo, DocumentIngestionService(repo)


def test_ingest_markdown_text_and_json(tmp_path, store):
    repo, service = store
    markdown = tmp_path / "guide.md"
    front = "\n".join(f"{field}: {json.dumps(value)}" for field, value in META.items())
    markdown.write_bytes(
        (f"---\n{front}\n---\n# Heading  \nCafe\u0301\n\n# More\nText\n").replace(
            "\n", "\r\n"
        ).encode("utf-8")
    )
    text = tmp_path / "guide.txt"
    text.write_text(f"---\n{front.replace('refunds\"', 'txt\"')}\n---\nPlain text",
                    encoding="utf-8")
    data = json_doc(tmp_path / "guide.json", source_uri="https://example.test/json")
    report = service.ingest_files([markdown, text, data], operation_id="load", actor=identity(),
                                  recorded_at=TIME)
    assert report.quarantined == ()
    assert report.result is not None
    assert len(report.result.knowledge_ids) == 3
    snap = report.result.snapshot_id
    record = repo.get(report.result.knowledge_ids[0], snapshot_id=snap)
    assert record == parse_document(markdown, recorded_at=TIME)
    assert record.content == "# Heading\nCaf\u00e9\n\n# More\nText"
    assert [chunk.content for chunk in repo.list_chunks(record.knowledge_id, snapshot_id=snap)] == [
        "# Heading\nCaf\u00e9", "# More\nText",
    ]
    assert repo.get(report.result.knowledge_ids[1], snapshot_id=snap).content == "Plain text"


def test_idempotency_and_content_dedup_preserve_scope(tmp_path, store):
    repo, service = store
    first = json_doc(tmp_path / "first.json")
    initial = service.ingest_files([first], operation_id="original", actor=identity(), recorded_at=TIME)
    assert service.ingest_files([first], operation_id="original", actor=identity(),
                                recorded_at=NEXT) == initial
    assert service.ingest_files([first, first], operation_id="retry", actor=identity(),
                                recorded_at=NEXT) == initial
    other = json_doc(tmp_path / "global.json", project_id=None, scope="global")
    result = service.ingest_files([other], operation_id="second", actor=identity(),
                                  recorded_at=NEXT).result
    assert initial.result.knowledge_ids != result.knowledge_ids
    assert len(repo.list_records(snapshot_id=result.snapshot_id)) == 2
    with sqlite3.connect(repo.path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM contents").fetchone()[0] == 1
    first_id = initial.result.knowledge_ids[0]
    assert repo.list_chunks(first_id, snapshot_id=initial.result.snapshot_id) == repo.list_chunks(
        first_id, snapshot_id=result.snapshot_id
    )
    assert service.ingest_files([first], operation_id="original", actor=identity(),
                                recorded_at=NEXT) == initial
    json_doc(first, title="Edited title")
    with pytest.raises(WriteConflict):
        service.ingest_files([first], operation_id="retry-edited", actor=identity(), recorded_at=NEXT)
    with pytest.raises(WriteConflict):
        service.ingest_files([first], operation_id="original", actor=identity(), recorded_at=NEXT)


def test_quarantines_missing_and_invalid_metadata(tmp_path, store):
    repo, service = store
    missing = tmp_path / "missing.txt"
    missing.write_text("Unclassified content", encoding="utf-8")
    incomplete = tmp_path / "wrong.json"
    incomplete.write_text(json.dumps(dict(META, content="Body", effective_from="2026-02-01")),
                          encoding="utf-8")
    duplicate = tmp_path / "duplicate.json"
    duplicate.write_text('{"scope":"global","scope":"project"}', encoding="utf-8")
    invalid_unicode = tmp_path / "invalid.json"
    invalid_unicode.write_text('{"content":"\\ud800"}', encoding="utf-8")
    no_role = json_doc(tmp_path / "role.json", allowed_roles=["invented"])
    bad_project = json_doc(tmp_path / "project.json", project_id="invented")
    pending = tmp_path / "pending.json"
    metadata = dict(META, source_uri="https://example.test/pending")
    del metadata["status"]
    pending.write_text(json.dumps({"metadata": metadata, "content": "Known but not approved"}),
                       encoding="utf-8")

    report = service.ingest_files([missing, incomplete, duplicate, invalid_unicode, no_role, bad_project, pending],
                                  operation_id="partial", actor=identity(), recorded_at=TIME)
    assert [item.code for item in report.quarantined] == [
        "missing_metadata", "invalid_metadata", "duplicate_metadata",
        "invalid_document_encoding", "unknown_role", "unknown_project",
    ]
    assert {"allowed_roles", "scope", "effective_from"} <= set(report.quarantined[0].fields)
    assert report.quarantined[1].fields == ("effective_from",)
    assert len(repo.list_pending(snapshot_id=report.result.snapshot_id)) == 1
    assert repo.list_effective(snapshot_id=report.result.snapshot_id, as_of=NEXT) == ()


def test_structured_ingest_checks_trusted_publisher_and_project(tmp_path, store):
    repo, service = store
    record = parse_document(json_doc(tmp_path / "doc.json"), recorded_at=TIME)
    before = repo.latest_snapshot_id()
    for actor in [identity("member"), identity(projects=("creator_marketing",))]:
        request = IngestionRequest(operation_id="publish", records=(record,), user_context=actor)
        with pytest.raises(AccessDenied):
            service.ingest(request)
    assert repo.latest_snapshot_id() == before
    request = IngestionRequest(operation_id="publish", records=(record,), user_context=identity())
    result = service.ingest(request)
    assert service.ingest(request) == result
    assert result.knowledge_ids == (record.knowledge_id,)


def test_reimport_does_not_resurrect_revoked_version(tmp_path, store):
    repo, service = store
    file = json_doc(tmp_path / "doc.json")
    result = service.ingest_files([file], operation_id="initial", actor=identity(),
                                  recorded_at=TIME).result
    record = repo.get(result.knowledge_ids[0], snapshot_id=result.snapshot_id)
    revoked = type(record).model_validate(dict(record.model_dump(), status="revoked", updated_at=NEXT))
    updated = service.ingest(IngestionRequest(operation_id="revoke", records=(revoked,),
                                              user_context=identity()))
    repeated = service.ingest_files([file], operation_id="reimport", actor=identity(),
                                    recorded_at=NEXT).result
    assert repeated == updated
    assert repo.get(record.knowledge_id, snapshot_id=repeated.snapshot_id).status == "revoked"
