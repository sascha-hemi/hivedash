"""In-memory brute-force brake for the local password login.

Deliberately process-local (no table, no extra service): this app runs as a single process, and
losing the counters on a restart only ever errs towards letting a login through. Pure of
FastAPI/DB imports and takes its clock as a parameter so it's unit-testable without sleeping.
"""
from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable


class FailureLimiter:
    """Blocks a key once it has collected `max_failures` failures within `window_seconds`."""

    def __init__(
        self, max_failures: int, window_seconds: float, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self.max_failures = max_failures
        self.window_seconds = window_seconds
        self._clock = clock
        self._failures: dict[str, deque[float]] = {}

    def _prune(self, key: str) -> deque[float] | None:
        failures = self._failures.get(key)
        if failures is None:
            return None
        cutoff = self._clock() - self.window_seconds
        while failures and failures[0] <= cutoff:
            failures.popleft()
        if not failures:
            del self._failures[key]
            return None
        return failures

    def retry_after(self, key: str) -> int:
        """Seconds until `key` may try again - 0 if it isn't blocked."""
        failures = self._prune(key)
        if failures is None or len(failures) < self.max_failures:
            return 0
        return max(1, int(failures[0] + self.window_seconds - self._clock()) + 1)

    def record_failure(self, key: str) -> None:
        self._prune(key)
        self._failures.setdefault(key, deque()).append(self._clock())
        if len(self._failures) > 10_000:  # bound memory under a spray of made-up keys
            for stale in [k for k in self._failures if k != key]:
                self._prune(stale)

    def reset(self, key: str) -> None:
        self._failures.pop(key, None)
