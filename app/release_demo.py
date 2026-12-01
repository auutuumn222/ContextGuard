"""Verified support materials and the same five development checks as Phase 3A."""

from pathlib import Path

from contextguard.contracts import AccessDenied, RecordNotFound
from contextguard.evaluation import Dataset
from scripts.feedback.demo_feedback_loop import Demo


class ReleaseDemoPlan:
    """Reuse the existing release scenario without its CLI, provider, or request ledger."""

    check = Demo.check
    plan = Demo.plan
    field = "单店首单补贴"

    def __init__(self, data: Path):
        dataset = Dataset(data)
        events = dataset.replays["changes"]
        self.event = next(row for row in events if row["topic"] == "m_subsidy")
        self.before = dataset.snapshots.load(self.event["before_snapshot"])
        self.after = dataset.snapshots.load(self.event["after_snapshot"])
        self.old = self.before[self.event["closed_version_id"]]
        self.new = self.after[self.event["new_version_id"]]
        relative = Path(self.new.source_uri)
        raw = (data.parent / relative).resolve()
        if not raw.is_relative_to((data / "raw").resolve()):
            raise ValueError("demo support material is outside the asset directory")
        if raw.read_text(encoding="utf-8").strip() != self.new.content.strip():
            raise ValueError("demo support material differs from the verified snapshot")

    def material(self, actor):
        if self.new.project_id not in actor.allowed_projects or actor.role not in self.new.allowed_roles:
            raise RecordNotFound()
        return {"id": self.new.knowledge_id, "title": self.new.title, "version": self.new.version,
                "source_uri": self.new.source_uri, "content": self.new.content,
                "effective_from": self.new.effective_from}

    def proposal(self, actor, detail, material_id):
        self.material(actor)
        record = detail["record"]
        if (material_id != self.new.knowledge_id or self.new.source_uri not in record["evidence_uris"]
                or self.old.knowledge_id not in detail["knowledge_ids"]
                or record["project_id"] != self.new.project_id):
            raise AccessDenied("support material must match the submitted evidence")
        return (self.new,)
