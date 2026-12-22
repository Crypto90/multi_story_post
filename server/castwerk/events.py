"""Tiny publish/subscribe bus that feeds the live updates of the web interface."""

from __future__ import annotations

import asyncio


class Bus:
    """``send`` may be called from any thread: half of the API runs in worker threads."""

    def __init__(self) -> None:
        self._listeners: dict[asyncio.Queue, asyncio.AbstractEventLoop] = {}

    def subscribe(self) -> asyncio.Queue:
        """A queue of events. None means that events were lost: the client has to connect again and reload."""
        queue: asyncio.Queue = asyncio.Queue(maxsize=200)
        self._listeners[queue] = asyncio.get_running_loop()
        return queue

    def unsubscribe(self, queue: asyncio.Queue) -> None:
        self._listeners.pop(queue, None)

    def send(self, kind: str, **data) -> None:
        for queue, loop in list(self._listeners.items()):
            try:
                loop.call_soon_threadsafe(self._put, queue, {"kind": kind, **data})
            except RuntimeError:
                self.unsubscribe(queue)  # the server is shutting down

    def _put(self, queue: asyncio.Queue, event: dict) -> None:
        if queue not in self._listeners:
            return
        if queue.full():
            self.unsubscribe(queue)
            while not queue.empty():
                queue.get_nowait()
            queue.put_nowait(None)
            return
        queue.put_nowait(event)
