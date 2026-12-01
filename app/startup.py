"""Backend composition and a persistent Phase 3B model request gate."""

from contextlib import contextmanager
import os
from pathlib import Path
import sqlite3

from contextguard.application import create_application
from contextguard.contracts import ModelError, ModelErrorCode
from contextguard.harness.demo import ExtractiveDemoModel

from .governance import FakeGovernanceService
from .reports import Reports
from .service import WebService


ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "results"


class LiveQuota:
    def __init__(self, path, limit):
        if not 1 <= limit <= 30:
            raise ValueError("request budget must be within the Phase 3B allocation")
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
    quota = None if offline else LiveQuota(base / "web-demo-phase3b-budget.sqlite",
                                          int(os.getenv("CONTEXTGUARD_WEB_MAX_REQUESTS", "30")))
    releases = os.getenv("CONTEXTGUARD_WEB_REPORTS", "phase24-pilot").split(",")
    governance = FakeGovernanceService() if fake_governance else None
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
