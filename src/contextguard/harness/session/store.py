"""Identity-bound session state and process-local compare-and-set storage."""

from datetime import UTC, datetime
from threading import Lock

from contextguard.contracts import AccessDenied, SessionState, UserContext, WriteConflict
from contextguard.contracts.common import ContractModel, NonBlank, Timestamp


class PendingTask(ContractModel):
    query: NonBlank
    as_of: Timestamp
    candidate_project_ids: frozenset[str] = frozenset()
    project_ids: frozenset[str] | None = None
    intent: str | None = None


class PendingConfirmation(ContractModel):
    request_id: NonBlank
    query_id: NonBlank
    trace_id: NonBlank
    knowledge_snapshot_id: NonBlank
    as_of: Timestamp
    project_ids: frozenset[str]
    conflicting_evidence_ids: frozenset[str]


class RuntimeSessionState(SessionState):
    """Runtime-owned continuation data persisted with the shared session fields."""

    global_scope_confirmed: bool = False
    pending_task: PendingTask | None = None
    confirmations: tuple[PendingConfirmation, ...] = ()
    updated_at: Timestamp | None = None


def check_identity(expected: UserContext, actual: UserContext) -> None:
    """Check stable authentication claims. The server may change its project hint."""
    if (
        expected.session_id != actual.session_id
        or expected.user_id != actual.user_id
        or expected.role != actual.role
        or expected.allowed_projects != actual.allowed_projects
    ):
        raise AccessDenied("session identity mismatch")


def new_session(identity: UserContext, snapshot_id: str) -> RuntimeSessionState:
    return RuntimeSessionState(
        identity=identity, session_id=identity.session_id, current_project=identity.current_project,
        knowledge_snapshot_id=snapshot_id,
    )


class InMemorySessionStore:
    """Stores immutable session values and rejects lost updates within one process."""

    def __init__(self) -> None:
        self._states: dict[str, SessionState] = {}
        self._lock = Lock()

    def get(self, identity: UserContext) -> SessionState | None:
        with self._lock:
            state = self._states.get(identity.session_id)
            if state is not None:
                check_identity(state.identity, identity)
            return state

    def remove(self, identity: UserContext) -> None:
        with self._lock:
            state = self._states.get(identity.session_id)
            if state is not None:
                check_identity(state.identity, identity)
                del self._states[identity.session_id]

    def save(self, state: SessionState, *, previous: SessionState | None) -> None:
        with self._lock:
            current = self._states.get(state.session_id)
            if current is not None:
                check_identity(current.identity, state.identity)
            if current != previous:
                raise WriteConflict("session changed during the turn")
            if isinstance(state, RuntimeSessionState) and state.updated_at is None:
                state = state.model_copy(update={"updated_at": datetime.now(UTC)})
            self._states[state.session_id] = state
