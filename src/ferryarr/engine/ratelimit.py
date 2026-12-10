"""Global speed limit: a token bucket shared by every download."""

from __future__ import annotations

import asyncio
import time


class RateLimiter:
    def __init__(self, rate: int = 0) -> None:
        self.rate = rate  # bytes per second; 0 = unlimited
        self._tokens = 0.0
        self._last = time.monotonic()
        self._lock = asyncio.Lock()

    def set_rate(self, rate: int) -> None:
        self.rate = rate

    async def consume(self, n: int) -> None:
        if self.rate <= 0:
            return
        async with self._lock:
            now = time.monotonic()
            self._tokens = min(self.rate, self._tokens + (now - self._last) * self.rate)
            self._last = now
            self._tokens -= n
            if self._tokens < 0:
                await asyncio.sleep(-self._tokens / self.rate)
