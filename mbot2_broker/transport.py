"""One FIFO and one writer per socket. No network awaits in session transitions."""

import asyncio
import logging
import time
from dataclasses import dataclass

from websockets.asyncio.server import ServerConnection

from .protocol import ERRORS, encode

log = logging.getLogger(__name__)


@dataclass
class Traffic:
    messages: int = 0
    bytes: int = 0
    failures: int = 0
    received: int = 0
    last_activity: float = 0


class Connection:
    def __init__(self, socket: ServerConnection, role: str, capacity: int, traffic: Traffic):
        self.socket = socket
        self.role = role
        self.traffic = traffic
        self.session_traffic: Traffic | None = None
        self.session_id: str | None = None
        self.initial = True
        self.seen: set[str] = set()
        self.generation = 0
        self.closing = False
        self.outbox: asyncio.Queue[tuple[str, int | None] | None] = asyncio.Queue(capacity + 2)
        # Reserve two slots for the terminal notification and close marker.
        self.capacity = capacity
        self.failed_attempts = 0
        self.window_start = 0.0
        self.messages = self.bytes = 0

    def admit(self, now: float, size: int) -> bool:
        """Limit work per connection before decoding or schema validation."""
        if now - self.window_start >= 1:
            self.window_start = now
            self.messages = self.bytes = 0
        self.messages += 1
        self.bytes += size
        return self.messages <= 500 and self.bytes <= 4 * 1024 * 1024

    @property
    def other(self) -> str:
        return "bridge" if self.role == "client" else "client"

    def send(self, raw: str, *, routed: bool = False) -> None:
        if self.closing:
            return
        if routed:
            assert self.session_traffic
            size = len(raw.encode())
            self.session_traffic.last_activity = time.monotonic()
            self.session_traffic.received += size
            self.traffic.received += size
        if self.outbox.qsize() >= self.capacity:
            self.abort("queue_full")
            return
        self.outbox.put_nowait((raw, self.generation if routed else None))

    def reject(self, request_id: str | None, code: int) -> None:
        log.warning("event=rpc_error role=%s code=%d", self.role, code)
        self.send(encode(id=request_id, error={"code": code, "message": ERRORS[code]}))

    def abort(self, reason: str) -> None:
        log.warning("event=connection_aborted role=%s reason=%s", self.role, reason)
        self.closing = True
        self.socket.transport.abort()

    def finish(self, final: str | None = None) -> None:
        if not self.closing:
            self.closing = True
            if final:
                self.outbox.put_nowait((final, None))
            self.outbox.put_nowait(None)

    async def write(self, timeout: int) -> None:
        try:
            while (item := await self.outbox.get()) is not None:
                raw, generation = item
                if generation is not None and generation != self.generation:
                    continue
                async with asyncio.timeout(timeout):
                    await self.socket.send(raw)
                if generation is not None:
                    assert self.session_traffic
                    size = len(raw.encode())
                    for counters in (self.traffic, self.session_traffic):
                        counters.messages += 1
                        counters.bytes += size
                del raw, item
            await self.socket.close()
        except TimeoutError:
            self.abort("send_timeout")
