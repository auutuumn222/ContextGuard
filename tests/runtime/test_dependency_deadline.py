from threading import Event
from time import monotonic

import pytest

from contextguard.harness.runtime import limits


@pytest.mark.parametrize("deadline_is_limiter", [False, True])
def test_wait_timeout_classifies_the_deadline_that_limited_the_wait(monkeypatch, deadline_is_limiter):
    release = Event()
    pool = limits.DependencyPool(1)
    # Simulate the wait expiring before monotonic crosses the deadline on this thread.
    monkeypatch.setattr(limits, "wait", lambda futures, timeout: (set(), set(futures)))
    try:
        deadline = monotonic() + (2 if deadline_is_limiter else 10)
        error = limits.BudgetExceeded if deadline_is_limiter else limits.DependencyTimeout
        with pytest.raises(error):
            pool.call(release.wait, deadline=deadline, timeout=5)
    finally:
        release.set()
        pool.close(wait_for_workers=True)
