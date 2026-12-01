"""Plan and validate version changes before publishing a snapshot."""

from collections.abc import Sequence

from contextguard.contracts import KnowledgeRecord, KnowledgeStatus, WriteConflict

_ACTIVE = KnowledgeStatus.ACTIVE
_PENDING = KnowledgeStatus.PENDING
_SUPERSEDED = KnowledgeStatus.SUPERSEDED
_REVOKED = KnowledgeStatus.REVOKED
FORMAL_STATUSES = frozenset({_ACTIVE, _SUPERSEDED})
_LIFECYCLE_FIELDS = {"status", "effective_from", "effective_to", "updated_at"}
_TRANSITIONS = {
    _ACTIVE: {_ACTIVE, _SUPERSEDED, _REVOKED},
    _PENDING: {_PENDING, _ACTIVE, _REVOKED},
    _SUPERSEDED: {_REVOKED},
    _REVOKED: set(),
}


def plan_changes(
    existing: dict[str, KnowledgeRecord], incoming: Sequence[KnowledgeRecord]
) -> dict[str, KnowledgeRecord]:
    versions = existing.copy()
    activated = []
    for record in incoming:
        previous = existing.get(record.knowledge_id)
        if previous == record:
            continue
        if previous is not None:
            _validate_edit(previous, record)
        versions[record.knowledge_id] = record
        if record.status == _ACTIVE and (previous is None or previous.status != _ACTIVE):
            activated.append(record)

    for record in activated:
        predecessor = versions.get(record.supersedes) if record.supersedes is not None else None
        if predecessor is None or predecessor.status != _ACTIVE:
            continue
        if (
            record.effective_from <= predecessor.effective_from
            or record.updated_at < predecessor.updated_at
            or (
                predecessor.knowledge_id in existing
                and record.updated_at <= existing[predecessor.knowledge_id].updated_at
            )
        ):
            raise WriteConflict("replacement must advance the predecessor's times")
        end = min(predecessor.effective_to or record.effective_from, record.effective_from)
        versions[predecessor.knowledge_id] = KnowledgeRecord.model_validate({
            **predecessor.model_dump(),
            "status": _SUPERSEDED if end <= record.updated_at else _ACTIVE,
            "effective_to": end,
            "updated_at": record.updated_at,
        })

    _validate_chains(versions)
    return {key: record for key, record in versions.items() if record != existing.get(key)}


def _validate_edit(before: KnowledgeRecord, after: KnowledgeRecord) -> None:
    if before.model_dump(exclude=_LIFECYCLE_FIELDS) != after.model_dump(exclude=_LIFECYCLE_FIELDS):
        raise WriteConflict("published version fields are immutable")
    if after.updated_at <= before.updated_at or after.status not in _TRANSITIONS[before.status]:
        raise WriteConflict("invalid or stale lifecycle update")
    if after.status == _SUPERSEDED and after.effective_to > after.updated_at:
        raise WriteConflict("a scheduled version remains active until its interval ends")
    if after.status in {_REVOKED, _SUPERSEDED} and (
        after.effective_from != before.effective_from
        or (after.status == _REVOKED and after.effective_to != before.effective_to)
        or (before.effective_to is not None and (
            after.effective_to is None or after.effective_to > before.effective_to
        ))
    ):
        raise WriteConflict("lifecycle update cannot extend or move the previous interval")


def _validate_chains(versions: dict[str, KnowledgeRecord]) -> None:
    successors: dict[str, KnowledgeRecord] = {}
    roots = []
    for record in versions.values():
        if record.supersedes is None:
            roots.append(record)
            continue
        predecessor = versions.get(record.supersedes)
        if predecessor is None:
            raise WriteConflict("version predecessor does not exist")
        if (record.document_id, record.scope, record.project_id) != (
            predecessor.document_id, predecessor.scope, predecessor.project_id
        ):
            raise WriteConflict("version predecessor is outside the document or scope")
        if predecessor.knowledge_id in successors:
            raise WriteConflict("version chain cannot branch")
        if predecessor.status == _PENDING:
            raise WriteConflict("pending versions cannot have successors")
        successors[predecessor.knowledge_id] = record

    visited = 0
    for root in roots:
        labels: set[str] = set()
        last_formal = None
        record = root
        while record is not None:
            successor = successors.get(record.knowledge_id)
            if record.version in labels:
                raise WriteConflict("version labels must be unique within a chain")
            if record.status == _SUPERSEDED and (successor is None or successor.status == _PENDING):
                raise WriteConflict("superseded versions require a published successor")
            if record.status in FORMAL_STATUSES:
                if last_formal is not None and (
                    last_formal.effective_to is None or record.effective_from < last_formal.effective_to
                ):
                    raise WriteConflict("formal version intervals overlap or are out of order")
                last_formal = record
            labels.add(record.version)
            visited += 1
            record = successor
    if visited != len(versions):
        raise WriteConflict("version chain contains a cycle")
