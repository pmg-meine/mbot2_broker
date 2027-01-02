"""Offline dashboard. The only data route is an authenticated read-only stream."""

import asyncio
import json
import logging
import secrets
from pathlib import Path

from aiohttp import web

from .config import DashboardConfig
from .monitoring import Monitor, Snapshot

log = logging.getLogger(__name__)
ASSETS = Path(__file__).parent / "web"
TYPES = {"index.html": "text/html", "dashboard.js": "text/javascript", "dashboard.css": "text/css"}
HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}


class Dashboard:
    def __init__(self, config: DashboardConfig, monitor: Monitor):
        self.config = config
        self.monitor = monitor
        self._secret = secrets.token_urlsafe(32)
        self._revoked = asyncio.Event()
        self._assets: dict[str, bytes] = {}
        self._snapshot: Snapshot | None = None
        self._payload = b""
        app = web.Application(client_max_size=1024)
        app.router.add_get("/api/live", self.live, allow_head=False)
        for name in TYPES:
            app.router.add_get("/" if name == "index.html" else "/" + name, self.asset)
        # HTTP parser errors can contain fragments of malformed authorization headers.
        wire_log = logging.Logger("dashboard.http")
        wire_log.disabled = True
        self.runner = web.AppRunner(
            app, logger=wire_log, access_log=None, shutdown_timeout=2, handler_cancellation=True
        )

    @property
    def link(self) -> str:
        return f"{self.config.advertised}/#token={self._secret}"

    def rotate(self) -> None:
        # Runs on the same event loop as stream admission, with no intervening await.
        self._secret = secrets.token_urlsafe(32)
        self._revoked.set()
        self._revoked = asyncio.Event()

    async def start(self) -> None:
        cfg = self.config
        await self.runner.setup()
        for name in TYPES:
            self._assets[name] = await asyncio.to_thread((ASSETS / name).read_bytes)
        site = web.TCPSite(self.runner, cfg.host, cfg.port, ssl_context=cfg.ssl)
        await site.start()
        self.monitor.dashboard_url = cfg.advertised
        log.info("event=dashboard_started endpoint=%s", cfg.advertised)
        if cfg.ssl is None and cfg.allow_insecure_lan:
            log.warning("event=dashboard_unencrypted Use only on a trusted LAN")

    async def close(self) -> None:
        self._revoked.set()
        self._secret = ""
        self.monitor.dashboard_url = None
        await self.runner.cleanup()

    async def asset(self, request: web.Request) -> web.Response:
        name = request.path[1:] or "index.html"
        return web.Response(body=self._assets[name], content_type=TYPES[name], headers=HEADERS)

    def payload(self) -> bytes:
        # A new sample replaces the entire dictionary. Encode it just once for all viewers.
        if self._snapshot is not self.monitor.latest:
            self._payload = json.dumps(self.monitor.latest, separators=(",", ":")).encode() + b"\n"
            self._snapshot = self.monitor.latest
        return self._payload

    async def live(self, request: web.Request) -> web.StreamResponse:
        auth = request.headers.getall("Authorization", [])
        if (
            not self._secret
            or len(auth) != 1
            or not auth[0].isascii()
            or not secrets.compare_digest(auth[0], "Bearer " + self._secret)
        ):
            return web.Response(status=401, headers=HEADERS)
        if self.monitor.viewers >= 64:
            return web.Response(status=503, headers=HEADERS)
        revoked = self._revoked
        response = web.StreamResponse(headers={**HEADERS, "Content-Type": "application/x-ndjson"})
        self.monitor.viewers += 1
        try:
            await response.prepare(request)
            while not revoked.is_set():
                if self.monitor.latest:
                    async with asyncio.timeout(2):
                        await response.write(self.payload())
                try:
                    await asyncio.wait_for(revoked.wait(), timeout=1)
                except TimeoutError:
                    continue
            async with asyncio.timeout(1):
                await response.write(b'{"revoked":true}\n')
                await response.write_eof()
        except (ConnectionError, TimeoutError):
            if request.transport:
                request.transport.close()
        finally:
            self.monitor.viewers -= 1
        return response
