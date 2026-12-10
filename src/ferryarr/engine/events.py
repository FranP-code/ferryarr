"""In-process pub/sub feeding the SSE stream."""

from __future__ import annotations

import asyncio
import contextlib
import itertools
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class BusEvent:
    id: int
    type: str
    data: dict[str, Any]


class EventBus:
    def __init__(self, queue_size: int = 1000) -> None:
        self._subs: set[asyncio.Queue[BusEvent]] = set()
        self._ids = itertools.count(1)
        self._queue_size = queue_size

    def publish(self, type_: str, data: dict[str, Any]) -> None:
        ev = BusEvent(next(self._ids), type_, data)
        for q in list(self._subs):
            if q.full():
                # A slow consumer loses its oldest events, never blocks the engine.
                with contextlib.suppress(asyncio.QueueEmpty):
                    q.get_nowait()
            q.put_nowait(ev)

    @contextlib.asynccontextmanager
    async def subscribe(self) -> AsyncIterator[asyncio.Queue[BusEvent]]:
        q: asyncio.Queue[BusEvent] = asyncio.Queue(self._queue_size)
        self._subs.add(q)
        try:
            yield q
        finally:
            self._subs.discard(q)

    @property
    def subscriber_count(self) -> int:
        return len(self._subs)
