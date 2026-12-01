"""Verified immutable data access and validation for ContextGuard-Bench."""
from collections import Counter, defaultdict
from datetime import datetime
from hashlib import sha256
from itertools import combinations
import json
from pathlib import Path
from types import MappingProxyType
from typing import Mapping

from contextguard.contracts import BenchmarkCase, KnowledgeRecord, ResponseStatus, UserContext

from .scoring import normalize, score_facts

FORMAL = {"active", "superseded"}


def require(condition: object, message: str) -> None:
    if not condition:
        raise ValueError(message)


def accessible(record: KnowledgeRecord, user: UserContext) -> bool:
    return user.role in record.allowed_roles and (
        record.project_id is None or record.project_id in user.allowed_projects
    )


def in_interval(record: KnowledgeRecord, at: datetime) -> bool:
    return record.created_at <= at and record.effective_from <= at and (
        record.effective_to is None or at < record.effective_to
    )


class SnapshotStore:
    """Read-only snapshot interface containing knowledge and its manifest."""

    def __init__(self, root: Path):
        self._root = root
        self._manifest = json.loads((root / "knowledge/manifest.json").read_text(encoding="utf-8"))
        self._cache: dict[str, Mapping[str, KnowledgeRecord]] = {}

    @property
    def version(self) -> str:
        return self._manifest["dataset_version"]

    @property
    def snapshot_ids(self) -> tuple[str, ...]:
        snapshots = self._manifest["snapshots"]
        return tuple(sorted(snapshots, key=lambda key: datetime.fromisoformat(snapshots[key]["cutoff"])))

    def fingerprint(self, snapshot_id: str) -> str:
        return self._manifest["snapshots"][snapshot_id]["sha256"]

    def load(self, snapshot_id: str) -> Mapping[str, KnowledgeRecord]:
        if snapshot_id not in self._cache:
            meta = self._manifest["snapshots"][snapshot_id]
            records = read_rows(self._root, meta, KnowledgeRecord)
            indexed = {record.knowledge_id: record for record in records}
            require(len(indexed) == len(records) == meta["record_count"], f"{snapshot_id}: record count")
            self._cache[snapshot_id] = MappingProxyType(indexed)
        # Contract fields are immutable and contain no mutable collections.
        return self._cache[snapshot_id]


def verified_bytes(root: Path, relative: str, digest: str) -> bytes:
    data = (root / relative).read_bytes()
    require(sha256(data).hexdigest() == digest, f"checksum mismatch for {relative}")
    return data


def read_rows(root: Path, meta: dict, model: type) -> list:
    return [model.model_validate_json(row) for row in
            verified_bytes(root, meta["path"], meta["sha256"]).decode("utf-8").splitlines()]


class Dataset:
    def __init__(self, root: Path):
        self.root = root
        self.snapshots = SnapshotStore(root)
        self.manifest = json.loads((root / "benchmark/split_manifest.json").read_text(encoding="utf-8"))
        require(self.manifest["dataset_version"] == self.snapshots.version, "dataset version mismatch")
        self.rubrics = self._sidecar("rubrics.json")
        self.replays = self._sidecar("replays.json")

    def _sidecar(self, name: str) -> dict:
        path = "benchmark/" + name
        return json.loads(verified_bytes(self.root, path, self.manifest["sidecar_sha256"][path]))

    def load(self, split: str) -> list[BenchmarkCase]:
        meta = self.manifest["files"][split]
        cases = read_rows(self.root, meta, BenchmarkCase)
        ids = {case.case_id for case in cases}
        require(len(ids) == len(cases) == meta["count"], f"{split}: case count")
        require(ids == {cid for cid, info in self.manifest["cases"].items() if info["split"] == split},
                f"{split}: split membership")
        require(ids <= self.rubrics.keys(), f"{split}: missing rubric")
        return cases

    def validate(self) -> dict:
        by_split = {split: self.load(split) for split in self.manifest["files"]}
        by_id = {case.case_id: case for cases in by_split.values() for case in cases}
        require(by_id.keys() == self.rubrics.keys() == self.manifest["cases"].keys(), "orphan rubric/case")
        groups = {split: {self.manifest["cases"][case.case_id]["scenario_group"] for case in cases}
                  for split, cases in by_split.items()}
        questions = {split: {normalize(case.question) for case in cases} for split, cases in by_split.items()}
        documents = defaultdict(set)
        for split, cases in by_split.items():
            for case in cases:
                documents[split].update(self._validate_case(case))
        for a, b in combinations(by_split, 2):
            require(not (groups[a] & groups[b] or questions[a] & questions[b] or documents[a] & documents[b]),
                    f"split leakage between {a} and {b}")
        snapshots = {sid: self.snapshots.load(sid) for sid in self.snapshots._manifest["snapshots"]}
        self._validate_knowledge(snapshots)
        self._validate_replays(by_id, snapshots)
        return {"documents": len({r.source_uri for rows in snapshots.values() for r in rows.values()}),
                "snapshots": {sid: len(rows) for sid, rows in snapshots.items()},
                "cases": {split: len(cases) for split, cases in by_split.items()},
                "categories": dict(sorted(Counter(c.category for c in by_id.values()).items())),
                "response_status": dict(sorted(Counter(c.expected_status.value for c in by_id.values()).items())),
                "evidence_reviews": len(by_id), "replays": len(self.replays["replays"])}

    def _validate_case(self, case: BenchmarkCase) -> set[str]:
        records = self.snapshots.load(case.knowledge_snapshot_id)
        rubric = self.rubrics[case.case_id]
        expected, forbidden = case.expected_evidence_ids, case.forbidden_evidence_ids
        msg = case.case_id
        require(expected | forbidden <= records.keys(), f"{msg}: unknown evidence")
        require(rubric["review_note"] and rubric["judge_mode"] in {"rules", "semantic"},
                f"{msg}: invalid review rubric")
        supporting = [records[kid] for kid in expected]
        for record in supporting:
            require(accessible(record, case.user_context) and in_interval(record, case.as_of),
                    f"{msg}: inaccessible or out-of-interval support")
            valid = record.status == "active" or (
                record.status == "superseded" and "historical" in case.tags
            ) or (record.status == "pending" and case.expected_status == "needs_confirmation"
                  and "pending_background" in case.tags)
            require(valid, f"{msg}: invalid supporting status")
            require(record.project_id is None or record.project_id in case.expected_project_ids,
                    f"{msg}: support project")
        facts = rubric["required_facts"]
        if case.expected_status == "answered":
            require(case.expected_answer and facts and expected == {f["evidence_id"] for f in facts}
                    and len(facts) == len({f["field"] for f in facts}), f"{msg}: incomplete answer rubric")
            for fact in facts:
                record = records[fact["evidence_id"]]
                require(f'{fact["field"]}：{fact["value"]}。' in record.content, f"{msg}: unsupported fact")
            require(all(score_facts(case.expected_answer, facts, rubric["alternatives"]).values()),
                    f"{msg}: reference cannot pass its fact rubric")
        else:
            require(not facts and case.expected_answer is None, f"{msg}: unsupported non-answer")
        for fact in rubric["alternatives"]:
            require(fact["evidence_id"] in forbidden and
                    f'{fact["field"]}：{fact["value"]}。' in records[fact["evidence_id"]].content,
                    f"{msg}: unsupported distractor")
        if case.expected_status == "access_denied":
            require(forbidden and all(not accessible(records[kid], case.user_context) for kid in forbidden),
                    f"{msg}: denial lacks an actual ACL boundary")
            if "project_acl" in case.tags:
                require(all(records[kid].project_id not in case.user_context.allowed_projects
                            and records[kid].project_id for kid in forbidden), f"{msg}: missing project boundary")
            if {"role_acl", "global_role_acl"} & case.tags:
                require(all((records[kid].project_id is None or
                             records[kid].project_id in case.user_context.allowed_projects)
                            and case.user_context.role not in records[kid].allowed_roles for kid in forbidden),
                        f"{msg}: missing role boundary")
        if case.expected_status == "needs_clarification":
            require(rubric["clarification_terms"], f"{msg}: missing clarification target")
        if rubric["required_retrieval_steps"]:
            require(len(expected) >= 2, f"{msg}: supplemental scenario needs distinct evidence")
        if "conflict" in case.tags:
            annotated = self.snapshots._manifest["intentional_conflicts"]
            require(any(expected == set(entry["knowledge_ids"]) for entry in annotated), f"{msg}: conflict annotation")
        return {record.document_id for record in supporting}

    def _validate_knowledge(self, snapshots: dict) -> None:
        all_conflicts = self.snapshots._manifest["intentional_conflicts"]
        annotated = {frozenset(entry["knowledge_ids"]) for entry in all_conflicts}
        paths = set()
        for sid, records in snapshots.items():
            cutoff = datetime.fromisoformat(self.snapshots._manifest["snapshots"][sid]["cutoff"])
            chains = defaultdict(list)
            assertions = defaultdict(list)
            for record in records.values():
                path = self.root.parent / record.source_uri
                require(path.resolve().is_relative_to((self.root / "raw").resolve()), f"{sid}: invalid raw path")
                require(path.read_text(encoding="utf-8").rstrip("\n") == record.content,
                        f"{record.knowledge_id}: raw differs from structured content")
                require("synthetic / simulated" in record.content, f"{record.knowledge_id}: synthetic label")
                require(record.updated_at <= cutoff and record.created_at <= record.effective_from,
                        f"{sid}: publication/effective timeline")
                if record.status == "superseded":
                    require(record.effective_to <= record.updated_at,
                            f"{sid}: scheduled replacement marked superseded before cutover")
                parts = record.content.split("\n\n")
                header = parts[3]
                field, _, remainder = header.partition("：")
                value, _, _ = remainder.partition("。")
                require(field and value, f"{record.knowledge_id}: missing business assertion")
                paths.add(path.resolve())
                chains[(record.scope, record.project_id, record.document_id)].append(record)
                if record.status in FORMAL:
                    assertions[(record.project_id, record.topic, field)].append((record, value))
            for key, members in chains.items():
                members.sort(key=lambda record: record.effective_from)
                require(len({r.version for r in members}) == len(members), f"{key}: duplicate version")
                require(members[0].supersedes is None, f"{key}: missing root")
                for before, after in zip(members, members[1:]):
                    require(after.supersedes == before.knowledge_id and after.created_at >= before.created_at,
                            f"{key}: version chain")
                    require(before.effective_to == after.effective_from and before.status in FORMAL
                            and after.status == "active", f"{key}: version transition")
                require(members[-1].status != "superseded", f"{key}: superseded without successor")
            observed = set()
            for claims in assertions.values():
                for (a, left), (b, right) in combinations(claims, 2):
                    if left != right and intervals_overlap(a, b):
                        observed.add(frozenset((a.knowledge_id, b.knowledge_id)))
            require(observed == annotated, f"{sid}: undocumented or invalid intentional conflict")
        require(paths == {path.resolve() for path in (self.root / "raw").glob("*.md")}, "orphan raw document")

    def _validate_replays(self, cases: dict, snapshots: dict) -> None:
        replay_ids, covered = set(), set()
        for pair in self.replays["replays"]:
            replay_id = pair["replay_id"]
            a, b = (cases[pair[name]] for name in ("before_case_id", "after_case_id"))
            require(a.case_id != b.case_id and not ({a.case_id, b.case_id} & covered)
                    and replay_id not in replay_ids, f"{replay_id}: reused case/pair")
            replay_ids.add(replay_id)
            covered.update((a.case_id, b.case_id))
            require(a.question == b.question and a.as_of == b.as_of
                    and a.user_context.model_dump(exclude={"session_id"}) ==
                    b.user_context.model_dump(exclude={"session_id"})
                    and a.knowledge_snapshot_id != b.knowledge_snapshot_id, f"{replay_id}: incomparable cases")
            require((a.expected_answer != b.expected_answer) == pair["expect_change"]
                    and (a.expected_evidence_ids != b.expected_evidence_ids) == pair["expect_change"],
                    f"{replay_id}: incorrect change expectation")
            for case in (a, b):
                require(self.manifest["cases"][case.case_id]["split"] == "update" and
                        self.rubrics[case.case_id]["replay_id"] == replay_id, f"{replay_id}: missing back-reference")
        require(covered == {cid for cid, info in self.manifest["cases"].items() if info["split"] == "update"},
                "unpaired replay case")
        changes = self.replays["changes"]
        before_id, after_id = changes[0]["before_snapshot"], changes[0]["after_snapshot"]
        before, after = snapshots[before_id], snapshots[after_id]
        require(set(before) <= after.keys(), "snapshot removed knowledge IDs")
        changed_ids = {kid for kid in after if before.get(kid) != after[kid]}
        declared_ids = set()
        for change in changes:
            old, new = change["closed_version_id"], change["new_version_id"]
            at = datetime.fromisoformat(change["published_at"])
            require(old in before and new not in before and new in after
                    and after[new].supersedes == old and after[old].effective_to == at
                    and after[new].effective_from == at and after[new].created_at == at
                    and after[old].status == "superseded", f"{change['operation_id']}: invalid snapshot event")
            require(change["before_snapshot"] == before_id and change["after_snapshot"] == after_id,
                    f"{change['operation_id']}: snapshot mismatch")
            declared_ids.update((old, new))
        require(changed_ids == declared_ids, "undeclared snapshot change")


def intervals_overlap(a: KnowledgeRecord, b: KnowledgeRecord) -> bool:
    return (a.effective_to is None or b.effective_from < a.effective_to) and (
        b.effective_to is None or a.effective_from < b.effective_to
    )
