"""Backend composition and a persistent Phase 3B model request gate."""

from contextlib import contextmanager
import os
from pathlib import Path
import sqlite3

from contextguard.application import create_application, v1_settings
from contextguard.contracts import ModelError, ModelErrorCode
from contextguard.feedback.agent_regression import AgentRegression
from contextguard.feedback.artifacts import SnapshotArtifacts
from contextguard.feedback.service import GovernancePermissions, SQLiteGovernance
from contextguard.feedback.storage import encode
from contextguard.harness.demo import ExtractiveDemoModel
from contextguard.harness.runtime import NativeOpenAICompatibleProvider
from contextguard.knowledge import KnowledgeAccessRules
from contextguard.observability import JSONLTraceRecorder
from contextguard.retrieval import BGEEmbeddingProvider, EmbeddingSettings

from .governance import FakeGovernanceService
from .release_demo import ReleaseDemoPlan
from .reports import Reports
from .serving import ServingApplication
from .service import WebService


ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "results"


class LiveQuota:
    def __init__(self, path, limit):
        if not 1 <= limit <= 100:
            raise ValueError("request budget must be between 1 and 100")
        self.path = path
        self.limit = limit
        with self._transaction() as db:
            db.execute("CREATE TABLE IF NOT EXISTS quota (id INTEGER PRIMARY KEY, used INTEGER, stopped INTEGER)")
            db.execute("INSERT OR IGNORE INTO quota VALUES (1, 0, 0)")

    @contextmanager
    def _transaction(self):
        db = sqlite3.connect(self.path)
        try:
            with db:
                yield db
        finally:
            db.close()

    def info(self):
        with self._transaction() as db:
            used, stopped = db.execute("SELECT used, stopped FROM quota WHERE id=1").fetchone()
        return {"used": used, "limit": self.limit, "stopped_http": stopped or None}

    def charge(self):
        with self._transaction() as db:
            updated = db.execute(
                "UPDATE quota SET used=used+1 WHERE id=1 AND stopped=0 AND used < ?", (self.limit,)
            )
            if updated.rowcount != 1:
                raise ModelError(ModelErrorCode.REQUEST_BUDGET)

    def stop(self, status):
        with self._transaction() as db:
            db.execute("UPDATE quota SET stopped=? WHERE id=1", (status,))


class QuotaTraceRecorder:
    def __init__(self, recorder, quota):
        self.recorder = recorder
        self.quota = quota

    def record(self, event):
        status = event.metadata.http_status
        if status in {402, 429}:
            self.quota.stop(status)
        self.recorder.record(event)


@contextmanager
def open_service():
    offline = os.getenv("CONTEXTGUARD_WEB_OFFLINE") == "1"
    fake_governance = os.getenv("CONTEXTGUARD_WEB_FAKE_GOVERNANCE") == "1"
    if fake_governance and not offline:
        raise ValueError("fake governance requires offline mode")
    base = RESULTS.resolve()
    workspace = Path(os.getenv("CONTEXTGUARD_WEB_WORKSPACE", str(base / "web-demo"))).resolve()
    if workspace.parent != base or not workspace.name.startswith("web-demo"):
        raise ValueError("Web workspace must be a dedicated results/web-demo* directory")
    workspace.mkdir(parents=True, exist_ok=True)
    quota = None if offline else LiveQuota(base / "web-demo-phase4-budget.sqlite",
                                          int(os.getenv("CONTEXTGUARD_WEB_MAX_REQUESTS", "100")))
    releases = os.getenv("CONTEXTGUARD_WEB_REPORTS", "phase24-pilot").split(",")
    governance = FakeGovernanceService() if fake_governance else None
    if not fake_governance:
        from contextlib import ExitStack
        import portalocker
        with ExitStack() as stack:
            stack.enter_context(portalocker.Lock(workspace / "service.lock", mode="a", timeout=0, fail_when_locked=True))
            plan = ReleaseDemoPlan(ROOT / "data")
            before = tuple(plan.before.values())
            rules = KnowledgeAccessRules(
                projects={row.project_id for row in before if row.project_id},
                roles={role for row in before for role in row.allowed_roles},
                project_publishers={"knowledge_maintainer"}, global_publishers=set(),
            )
            artifacts = SnapshotArtifacts(workspace, rules, BGEEmbeddingProvider(EmbeddingSettings()))
            governance = SQLiteGovernance(workspace, artifacts, GovernancePermissions(
                frozenset({"knowledge_maintainer"}), frozenset({"knowledge_maintainer"}),
            ))
            trace = JSONLTraceRecorder(workspace / "agent.trace.jsonl")
            recorder = QuotaTraceRecorder(trace, quota) if quota else trace
            model = (ExtractiveDemoModel() if offline else stack.enter_context(
                NativeOpenAICompatibleProvider(v1_settings(), request_gate=quota.charge)))

            def log_case(row):
                with (workspace / "regression-turns.jsonl").open("a", encoding="utf-8") as stream:
                    stream.write(encode(row) + "\n")

            if not offline:
                governance.agent_regression = AgentRegression(model, trace, plan.plan, record_case=log_case)
                governance.agent_regression.recorder = recorder
            governance.initialize(plan.event["before_snapshot"], before)
            application = ServingApplication(governance, model, trace, recorder, offline=offline)
            with application.open_snapshot(application.active_snapshot_id):
                pass
            service = WebService(application, Reports(ROOT, releases=tuple(filter(None, releases))),
                                 governance=governance, release_plan=plan, serialize_turns=True)
            service.mode = "offline" if offline else "live"
            service.governance_mode = "real"
            service.quota = quota
            yield service
        return
    with create_application(
        ROOT / "data", workspace, offline=offline, provider=ExtractiveDemoModel() if offline else None,
        quota=quota, auxiliary_models=not offline,
    ) as application:
        if quota:
            application.runtime.recorder = QuotaTraceRecorder(application.trace, quota)
        service = WebService(application, Reports(ROOT, releases=tuple(filter(None, releases))),
                             governance=governance, governance_reader=governance, serialize_turns=not offline)
        service.mode = "offline" if offline else "live"
        service.governance_mode = "fake" if governance else "unavailable"
        service.quota = quota
        yield service
