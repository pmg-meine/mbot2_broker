"""Sample the event-loop-owned broker once for all read-only consumers."""

import asyncio
import logging
import time
from typing import Any

import psutil

from . import __version__
from .broker import Broker
from .protocol import VERSION
from .sessions import Session

log = logging.getLogger(__name__)
Snapshot = dict[str, Any]


def session_summary(session: Session, now: float) -> Snapshot:
    client = session.online("client") is not None
    bridge = session.online("bridge") is not None
    reserved = "bridge" in session.slots
    status = "reconnecting"
    if client:
        if bridge:
            status = "paired"
        elif not reserved:
            status = "waiting"
    return {
        "name": f"Session {session.number:02d}",
        "browser": "online" if client else "offline",
        "bridge": "online" if bridge else "offline" if reserved else "absent",
        "status": status,
        "age": int(now - session.created),
        "inactive": int(now - session.traffic.last_activity),
        "messages": session.traffic.messages,
        "bytes": session.traffic.bytes,
        "received": session.traffic.received,
    }


class Monitor:
    """Publish fresh dictionaries. Never share live session objects, IDs or payloads."""

    def __init__(self, broker: Broker):
        self.broker = broker
        self.viewers = 0
        self.dashboard_url: str | None = None
        self.started = self.previous = time.monotonic()
        self.previous_rx = self.previous_tx = 0
        self.latest: Snapshot = {}
        self.process: psutil.Process | None = None

    def resources(self) -> tuple[float | None, int | None]:
        try:
            if self.process is None:
                self.process = psutil.Process()
            return self.process.cpu_percent(), self.process.memory_info().rss
        except (OSError, psutil.Error):
            return None, None

    async def sample(self) -> Snapshot:
        cpu, memory = await asyncio.to_thread(self.resources)
        now = time.monotonic()
        elapsed = max(now - self.previous, 0.001)
        stats = self.broker.stats()
        cfg = self.broker.cfg
        self.latest = {
            "status": "Running" if not self.broker.stopping else "Stopping",
            "version": __version__,
            "protocol": VERSION,
            "uptime": int(now - self.started),
            "browser_url": cfg.browser.url,
            "bridge_url": cfg.bridge.url,
            "advertised_url": cfg.advertised,
            "dashboard_url": self.dashboard_url,
            "classroom": cfg.classroom_status,
            "unencrypted": cfg.mode == "disabled",
            "capacity": cfg.max_sessions,
            "viewers": self.viewers,
            "cpu": cpu,
            "memory": memory,
            "rx": (stats["received"] - self.previous_rx) / elapsed / 1000,
            "tx": (stats["bytes"] - self.previous_tx) / elapsed / 1000,
            **stats,
            "sessions": [session_summary(s, now) for s in self.broker.sessions.active.values()],
            "presence": [
                {
                    "name": entry.label,
                    "browser": "online" if conn.role == "client" else "absent",
                    "bridge": "online" if conn.role == "bridge" else "absent",
                    "status": "classroom",
                    "age": int(now - entry.created),
                    "inactive": None,
                    "messages": 0,
                    "bytes": 0,
                    "received": 0,
                }
                for conn, entry in self.broker.classroom.active.items()
            ],
        }
        self.previous, self.previous_rx, self.previous_tx = now, stats["received"], stats["bytes"]
        return self.latest

    async def run(self) -> None:
        while True:
            try:
                await self.sample()
            except Exception as exc:
                log.warning("event=monitor_unavailable type=%s", type(exc).__name__)
            await asyncio.sleep(1)
