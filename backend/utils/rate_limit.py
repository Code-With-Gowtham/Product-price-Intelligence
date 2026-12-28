"""Small in-memory limiter for sign-in and sign-up attempts.

Counts are kept per process. That is enough for a single server; with several workers or
servers, move the counts to a shared store such as Redis.
"""
import math
import threading
import time
from collections import deque

from fastapi import HTTPException, Request


class AttemptLimiter:
    def __init__(self, max_attempts: int, window_seconds: int):
        self.max_attempts = max_attempts
        self.window = window_seconds
        self._attempts: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def _recent(self, key: str, now: float) -> deque[float]:
        attempts = self._attempts.setdefault(key, deque())
        while attempts and attempts[0] <= now - self.window:
            attempts.popleft()
        return attempts

    def retry_after(self, key: str) -> int:
        """Seconds until another attempt is allowed; 0 when allowed now."""
        now = time.monotonic()
        with self._lock:
            attempts = self._recent(key, now)
            if len(attempts) < self.max_attempts:
                return 0
            return max(1, math.ceil(attempts[0] + self.window - now))

    def record(self, key: str) -> None:
        now = time.monotonic()
        with self._lock:
            self._recent(key, now).append(now)
            if len(self._attempts) > 10_000:  # forget idle keys so memory stays bounded
                for stale in [k for k, v in self._attempts.items() if not v or v[-1] <= now - self.window]:
                    del self._attempts[stale]

    def reset(self, key: str) -> None:
        with self._lock:
            self._attempts.pop(key, None)

    def clear(self) -> None:
        with self._lock:
            self._attempts.clear()


# Failed sign-ins: 5 per email and 20 per network address in 15 minutes.
failed_logins_by_email = AttemptLimiter(5, 15 * 60)
failed_logins_by_ip = AttemptLimiter(20, 15 * 60)
# New accounts: 10 per network address per hour.
registrations_by_ip = AttemptLimiter(10, 60 * 60)


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def raise_if_limited(*checks: tuple[AttemptLimiter, str]) -> None:
    wait = max(limiter.retry_after(key) for limiter, key in checks)
    if wait:
        minutes = math.ceil(wait / 60)
        raise HTTPException(
            status_code=429,
            detail=f"Too many attempts. Please wait {minutes} minute{'s' if minutes != 1 else ''} and try again.",
            headers={"Retry-After": str(wait)},
        )


def reset_all() -> None:
    """For tests."""
    for limiter in (failed_logins_by_email, failed_logins_by_ip, registrations_by_ip):
        limiter.clear()
