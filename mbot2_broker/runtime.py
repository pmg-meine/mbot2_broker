"""Own the broker and optional monitoring services on one asyncio event loop."""

import asyncio
import logging
import webbrowser
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from .broker import Broker
from .config import Config
from .dashboard import Dashboard
from .monitoring import Monitor

log = logging.getLogger(__name__)


def open_link(link: str) -> bool:
    try:
        return webbrowser.open(link)
    except Exception:
        # A browser invocation error can include the complete command line.
        return False


@asynccontextmanager
async def monitored_broker(config: Config) -> AsyncIterator[Dashboard]:
    broker = Broker(config)
    async with broker.running():
        monitor = Monitor(broker)
        dashboard = Dashboard(config.dashboard, monitor)
        try:
            try:
                await dashboard.start()
            except OSError as exc:
                log.error("event=dashboard_unavailable type=%s", type(exc).__name__)
            sampler = asyncio.create_task(monitor.run())
            try:
                yield dashboard
            finally:
                sampler.cancel()
                await asyncio.gather(sampler, return_exceptions=True)
        finally:
            await dashboard.close()
