"""Per-turn limits and a bounded pool for synchronous dependency calls."""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, wait
from contextvars import copy_context
from threading import BoundedSemaphore
from time import monotonic
from typing import TypeVar

from pydantic import Field, NonNegativeInt, PositiveInt

from contextguard.contracts import BackendError, LLMRequest
from contextguard.contracts.common import ContractModel

T = TypeVar("T")


class RuntimeConfig(ContractModel):
    max_steps: PositiveInt = 8
    max_additional_retrievals: NonNegativeInt = 2
    max_model_calls: PositiveInt = 12
    max_action_repairs: NonNegativeInt = 2
    max_answer_repairs: NonNegativeInt = 1
    token_budget: PositiveInt = 65536
    max_action_tokens: PositiveInt = 512
    max_answer_tokens: PositiveInt = 1200
    tool_timeout_seconds: float = Field(default=30, gt=0)
    session_timeout_seconds: float = Field(default=120, gt=0)
    idle_timeout_seconds: float | None = Field(default=None, gt=0)
    max_clarifications: PositiveInt = 2
    history_turns: PositiveInt = 12
    top_k: PositiveInt = 6
    dependency_workers: PositiveInt = 4
    automatic_single_actions: bool = False
    temperature: float = Field(default=0, ge=0, le=2)


class BudgetExceeded(Exception):
    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


class DependencyTimeout(TimeoutError):
    pass


class DependencyPool:
    def __init__(self, workers: int) -> None:
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="contextguard")
        self._slots = BoundedSemaphore(workers)

    def close(self, *, wait_for_workers: bool = False) -> None:
        self._pool.shutdown(wait=wait_for_workers, cancel_futures=True)

    def call(self, function: Callable[[], T], *, deadline: float, timeout: float) -> T:
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise BudgetExceeded("session_timeout")
        if not self._slots.acquire(blocking=False):
            raise BackendError("dependency worker pool is occupied")
        try:
            future = self._pool.submit(copy_context().run, function)
        except BaseException:
            self._slots.release()
            raise
        future.add_done_callback(lambda _: self._slots.release())
        finished, _ = wait((future,), timeout=min(remaining, timeout))
        if finished:
            return future.result()
        future.cancel()
        if remaining <= timeout or monotonic() >= deadline:
            raise BudgetExceeded("session_timeout")
        raise DependencyTimeout("dependency deadline exceeded")


def estimate_request(request: LLMRequest, functions_json: str = "") -> int:
    """Count UTF-8 bytes plus framing as a conservative, provider-neutral estimate."""
    return 32 + len(functions_json.encode()) + sum(12 + len(message.content.encode()) for message in request.messages)
