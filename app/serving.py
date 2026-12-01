"""Pin Phase 3A serving bundles per turn while keeping one session store."""

from contextlib import contextmanager

from contextguard.application import AgentApplication
from contextguard.contracts import RecordNotFound
from contextguard.harness.session import InMemorySessionStore


class ServingApplication:
    demo_identity = AgentApplication.demo_identity
    presets = AgentApplication.presets

    def __init__(self, governance, model, trace, recorder, *, offline=False):
        self.governance = governance
        self.knowledge = governance.artifacts
        self.provider = model
        self.trace = trace
        self.recorder = recorder
        self.offline = offline
        self.sessions = InMemorySessionStore()

    @property
    def active_snapshot_id(self):
        return self.governance.active_snapshot_id

    def served(self, snapshot_id):
        with self.governance.store.transaction() as db:
            if not db.optional("served", snapshot_id):
                raise RecordNotFound("snapshot has not served public requests")

    @contextmanager
    def open_snapshot(self, snapshot_id):
        with self.governance.store.transaction() as db:
            if not db.optional("served", snapshot_id):
                raise RecordNotFound()
            binding = self.governance._binding(db, snapshot_id)
        with self.knowledge.open([binding]) as snapshots:
            yield snapshots[snapshot_id]

    def forget(self, identity):
        self.sessions.remove(identity)

    def run(self, request, snapshot_id, *, wrap):
        with self.open_snapshot(snapshot_id) as resource:
            app = AgentApplication(
                self.knowledge, {snapshot_id: resource}, self.provider, self.trace,
                auxiliary_models=not self.offline,
            )
            app.runtime.sessions = self.sessions
            app.runtime.recorder = self.recorder
            app.runtime.retrievers = {key: wrap(value) for key, value in app.runtime.retrievers.items()}
            try:
                return app.run(request, snapshot_id)
            finally:
                app.close()
