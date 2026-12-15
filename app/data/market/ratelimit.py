"""Thread-safe token bucket for polite API usage."""
from __future__ import annotations

import threading
import time


class TokenBucket:
    def __init__(self, rate_per_minute: float, burst: int | None = None):
        self.rate = rate_per_minute / 60.0
        self.capacity = burst or max(1, int(rate_per_minute // 6) or 1)
        self.tokens = float(self.capacity)
        self.updated = time.monotonic()
        self._lock = threading.Lock()

    def acquire(self, n: float = 1.0) -> None:
        while True:
            with self._lock:
                now = time.monotonic()
                self.tokens = min(self.capacity, self.tokens + (now - self.updated) * self.rate)
                self.updated = now
                if self.tokens >= n:
                    self.tokens -= n
                    return
                wait = (n - self.tokens) / self.rate
            time.sleep(min(wait, 5.0))
