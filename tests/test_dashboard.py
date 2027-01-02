"""Live dashboard checks over real, isolated HTTP and WebSocket listeners."""

import asyncio
import json
import os
import queue
import signal
import socket
import ssl
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import replace
from urllib.parse import urlsplit

import aiohttp
import pytest
from test_websockets import bridge, browser, call, create, forward, hello, join, pair, receive, settings

from mbot2_broker.broker import Broker
from mbot2_broker.config import DashboardConfig
from mbot2_broker.monitoring import Monitor
from mbot2_broker.protocol import VERSION
from mbot2_broker.runtime import monitored_broker


@pytest.fixture
def config(unused_tcp_port_factory):
    base = settings()
    return replace(
        base,
        browser=replace(base.browser, port=unused_tcp_port_factory()),
        bridge=replace(base.bridge, port=unused_tcp_port_factory()),
        dashboard=DashboardConfig.parse({"port": unused_tcp_port_factory()}),
    )


def headers(link):
    fragment = urlsplit(link).fragment
    assert fragment.startswith("token=") and len(fragment) == 49
    return {"Authorization": "Bearer " + fragment[6:]}


async def until(response, predicate):
    async with asyncio.timeout(5):
        while line := await response.content.readline():
            item = json.loads(line)
            if predicate(item):
                return item
        pytest.fail("Stream ended prematurely")


async def test_snapshot_lifecycle_and_utf8_data(config):
    broker = Broker(config)
    async with broker.running() as ports:
        monitor = Monitor(broker)
        c = await browser(ports[0])
        info = await create(c)
        waiting = await monitor.sample()
        assert waiting["active"] == waiting["waiting"] == 1
        assert waiting["sessions"][0]["status"] == "waiting"
        assert waiting["bytes"] == waiting["received"] == 0
        b = await bridge(ports[1])
        binding = (await join(b, info))["result"]
        await receive(c)
        await hello(c, b)
        before = await monitor.sample()
        msg = dict(
            jsonrpc="2.0",
            method="console.output",
            params=dict(subscriptionId="s", droppedBytes=0, text="private €"),
        )
        await forward(b, c, msg)
        size = len(json.dumps(msg, ensure_ascii=False, indent=1).encode())
        snapshot = await monitor.sample()
        row = snapshot["sessions"][0]
        assert row["name"] == "Session 01" and row["status"] == "paired"
        assert row["bytes"] == snapshot["bytes"] == before["bytes"] + size
        assert row["received"] == snapshot["received"] == before["received"] + size
        assert row["messages"] == snapshot["messages"] == 3
        assert snapshot["rx"] > 0 and snapshot["tx"] > 0
        assert snapshot["memory"] > 0 and snapshot["cpu"] >= 0
        for secret in (
            "private",
            info["sessionId"],
            info["resumeToken"],
            info["pairing"]["pairingToken"],
            binding["resumeToken"],
        ):
            assert secret not in json.dumps(snapshot)
        await b.close()
        await receive(c)
        lost = await monitor.sample()
        assert lost["disconnected"] == 1 and lost["sessions"][0]["bridge"] == "offline"
        b = await bridge(ports[1])
        await call(
            b,
            "back",
            "session.resume",
            versions=[VERSION],
            sessionId=info["sessionId"],
            role="bridge",
            resumeToken=binding["resumeToken"],
        )
        await receive(c)
        resumed = await monitor.sample()
        assert resumed["sessions"][0]["name"] == row["name"]
        assert resumed["paired"] == 1
        assert waiting["waiting"] == 1  # published data is independent
        broker.sessions.sweep(time.monotonic() + config.lifetime_seconds)
        assert not (await monitor.sample())["sessions"]
        await create(await browser(ports[0]))
        assert (await monitor.sample())["sessions"][0]["name"] == "Session 02"


async def test_stream_auth_rotation_and_session_isolation(config, caplog):
    ports = (config.browser.port, config.bridge.port)
    url = config.dashboard.advertised
    stream = url + "/api/live"
    async with aiohttp.ClientSession() as http, monitored_broker(config) as dashboard:
        first = dashboard.link
        assert first.startswith(url + "/#token=")
        auth = headers(first)
        for route in ("/", "/dashboard.js", "/dashboard.css"):
            async with http.get(url + route) as asset:
                assert asset.status == 200 and asset.headers["Cache-Control"] == "no-store"
                assert first.split("#token=")[1] not in await asset.text()
        for bad in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": "Basic invalid"}):
            async with http.get(stream, headers=bad) as response:
                assert response.status == 401 and not await response.read()
        async with http.get(stream + "?token=invalid") as response:
            assert response.status == 401
        async with http.post(url + "/api/rotate", headers=auth) as response:
            assert response.status == 404
        assert dashboard.monitor.viewers == 0

        c, b, info, _ = await pair(ports)
        await hello(c, b)
        waiting = await browser(ports[0])
        pending = await create(waiting)
        viewers = await asyncio.gather(http.get(stream, headers=auth), http.get(stream, headers=auth))
        for viewer in viewers:
            assert viewer.status == 200
            snapshot = await until(viewer, lambda s: s["viewers"] == 2 and s["active"] == 2)
            assert snapshot["paired"] == snapshot["waiting"] == 1
            assert snapshot["dashboard_url"] == url
            assert info["sessionId"] not in json.dumps(snapshot)
        dashboard.rotate()
        assert first != dashboard.link
        for viewer in viewers:
            await until(viewer, lambda s: s.get("revoked"))
            assert await viewer.read() == b""
        assert dashboard.monitor.viewers == 0
        async with http.get(stream, headers=auth) as denied:
            assert denied.status == 401
        await forward(c, b, dict(jsonrpc="2.0", id="after", method="bridge.ping", params={}))
        await forward(b, c, dict(jsonrpc="2.0", id="after", result={}))
        second = await bridge(ports[1])
        assert "result" in await join(second, pending)
        async with http.get(stream, headers=headers(dashboard.link)) as fresh:
            assert (await until(fresh, lambda s: s["paired"] == 2))["active"] == 2
        async with asyncio.timeout(3):
            while dashboard.monitor.viewers:
                await asyncio.sleep(0.02)
        assert first.split("#token=")[1] not in caplog.text
        assert dashboard.link.split("#token=")[1] not in caplog.text
        assert "result" in await call(c, "check", "session.getStatus", sessionId=info["sessionId"])
    assert not dashboard.monitor.broker.connections
    assert not dashboard.monitor.broker.sessions.active


async def test_restart_and_shutdown_with_viewer(config):
    async with aiohttp.ClientSession() as http:
        async with monitored_broker(config) as dashboard:
            link = dashboard.link
            live = await http.get(config.dashboard.advertised + "/api/live", headers=headers(link))
            assert live.status == 200
            await until(live, lambda s: s["status"] == "Running")
        assert dashboard.monitor.viewers == 0
        assert await asyncio.wait_for(live.read(), 2) is not None
        async with monitored_broker(config) as restarted:
            assert link != restarted.link
            async with http.get(config.dashboard.advertised + "/api/live", headers=headers(link)) as denied:
                assert denied.status == 401


async def test_dashboard_bind_failure_keeps_broker(config):
    with socket.socket() as occupied:
        occupied.bind((config.dashboard.host, config.dashboard.port))
        occupied.listen()
        async with monitored_broker(config) as dashboard:
            assert dashboard.monitor.dashboard_url is None
            client, peer, *_ = await pair((config.browser.port, config.bridge.port))
            await hello(client, peer)


@pytest.mark.parametrize(
    "changes",
    [
        {"host": "0.0.0.0"},
        {"host": "192.168.1.23"},
        {"host": "0.0.0.0", "advertised_endpoint": "http://192.168.1.23:8767"},
        {"host": "0.0.0.0", "allow_insecure_lan": True, "advertised_endpoint": "http://8.8.8.8:8767"},
        {"host": "0.0.0.0", "allow_insecure_lan": True, "advertised_endpoint": "http://room.example:8767"},
        {"advertised_endpoint": "http://127.0.0.1:8767/#token=bad"},
        {"advertised_endpoint": "http://user@127.0.0.1:8767"},
        {"advertised_endpoint": "https://127.0.0.1:8767"},
        {"advertised_endpoint": "http://127.0.0.1:8768"},
        {"certificate": "test"},
    ],
)
def test_bad_dashboard_configuration(changes):
    with pytest.raises(ValueError):
        DashboardConfig.parse(changes)


def test_lan_requires_separate_opt_in():
    cfg = DashboardConfig.parse(
        {"host": "0.0.0.0", "advertised_endpoint": "http://10.12.0.42:8767", "allow_insecure_lan": True}
    )
    assert cfg.ssl is None and cfg.advertised == "http://10.12.0.42:8767"
    assert DashboardConfig.parse({}).advertised == "http://127.0.0.1:8767"


async def test_https_dashboard(config, certificate):
    pem, key = certificate
    options = dict(port=config.dashboard.port, certificate=str(pem), private_key=str(key))
    tls = DashboardConfig.parse(options)
    context = ssl.create_default_context(cafile=str(pem))
    async with monitored_broker(replace(config, dashboard=tls)) as dashboard, aiohttp.ClientSession() as http:
        assert dashboard.link.startswith("https://")
        async with http.get(
            tls.advertised + "/api/live", headers=headers(dashboard.link), ssl=context
        ) as stream:
            assert stream.status == 200
    with pytest.raises(ValueError, match="SAN"):
        DashboardConfig.parse(dict(options, host="10.0.0.12"))


def test_headless_imports_without_tk():
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; sys.modules['tkinter']=None; from mbot2_broker.application import Application; "
            "assert Application().start(['config','validate']) == 0; assert 'mbot2_broker.desktop' not in sys.modules",
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


async def test_run_serves_students_without_tk_or_dashboard(config, monkeypatch):
    from mbot2_broker.application import run_broker

    monkeypatch.setitem(sys.modules, "tkinter", None)
    signals: dict[signal.Signals, Callable[[], None]] = {}
    monkeypatch.setattr(asyncio.get_running_loop(), "add_signal_handler", signals.__setitem__)
    with socket.socket() as occupied:
        occupied.bind((config.dashboard.host, config.dashboard.port))
        occupied.listen()
        async with asyncio.TaskGroup() as group, asyncio.timeout(5):
            broker = group.create_task(run_broker(config))
            while True:
                try:
                    client = await browser(config.browser.port)
                except ConnectionRefusedError:
                    await asyncio.sleep(0.01)
                else:
                    break
            await create(client)
            signals[signal.SIGTERM]()
            assert (await receive(client))["method"] == "session.closed"
            await client.wait_closed()
            await broker


@pytest.mark.skipif(
    os.getenv("MBOT2_TEST_DESKTOP") != "1", reason="requires a desktop and Playwright Chromium"
)
async def test_desktop_and_browser(config, monkeypatch):
    """Drive real Tk buttons and two browser tabs without using the operator's clipboard or browser."""
    from importlib import import_module

    from test_classroom import interfaces, register, school_data

    from mbot2_broker import desktop
    from mbot2_broker.config import Config

    with interfaces("10.10.1.20"):
        school = Config.parse(school_data())
    config = replace(config, room=school.room, classroom_status=school.classroom_status)
    playwright = import_module("playwright.async_api")
    opened: queue.SimpleQueue[str] = queue.SimpleQueue()
    copied: list[str] = []
    root = desktop.tk.Tk()
    root.withdraw()

    def open_browser(link: str) -> bool:
        opened.put(link)
        return True

    monkeypatch.setattr(desktop, "open_link", open_browser)
    monkeypatch.setattr(root, "clipboard_clear", copied.clear)
    monkeypatch.setattr(root, "clipboard_append", copied.append)
    monkeypatch.setattr(desktop.messagebox, "askyesno", lambda *args, **kwargs: True)
    ui = desktop.Desktop(root, config)

    async def pump_until(done):
        async with asyncio.timeout(6):
            while not done():
                root.update()
                await asyncio.sleep(0.02)

    try:
        await pump_until(lambda: ui.values["status"].get().endswith("Running"))
        ui.show_qr()
        assert ui.qr_window and ui.qr_image.width() > 200
        ui.qr_window.destroy()
        ui.actions[0].invoke()
        ui.actions[1].invoke()
        await pump_until(lambda: copied and not opened.empty())
        assert copied[0] == opened.get_nowait()
        ports = (config.browser.port, config.bridge.port)
        c, b, *_ = await pair(ports)
        await hello(c, b)
        other, peer, info, _ = await pair(ports)
        await hello(other, peer)
        tablet = await bridge(ports[1])
        await register(tablet, "ipad")
        await pump_until(lambda: ui.roster.exists("iPad 01"))
        async with playwright.async_playwright() as pw:
            chromium = await pw.chromium.launch()
            pages = [await chromium.new_page() for _ in range(2)]
            for page in pages:
                page.set_default_timeout(5000)
                await page.goto(copied[0])
                await page.wait_for_selector("main")
                assert not urlsplit(page.url).fragment
            await pages[0].reload()
            await pages[1].get_by_role("button", name="iPad 01").click()
            assert (
                await pages[1].locator("#detailTitle").text_content()
                == "Classroom only · No hardware session"
            )
            assert await pages[1].locator("#classroom").text_content() == school.classroom_status
            await pages[0].get_by_role("button", name="Session 02").click()
            await pump_until(lambda: ui.values["viewers"].get() == "2")
            await peer.close()
            await receive(other)
            await pages[0].locator("#badge", has_text="Reconnecting").wait_for()
            assert await pages[0].locator("#name").text_content() == "Session 02"
            await call(other, "end", "session.close", sessionId=info["sessionId"])
            await pages[0].get_by_text("Session 02 has ended or expired.").wait_for()
            ui.actions[2].invoke()
            for page in pages:
                await page.get_by_text("Access revoked").wait_for()
                assert await page.evaluate("sessionStorage.length") == 0
                assert not await page.locator("tbody").count()
            await forward(c, b, dict(jsonrpc="2.0", id="alive", method="bridge.ping", params={}))
            copied.clear()
            ui.actions[1].invoke()
            await pump_until(lambda: copied)
            await pages[0].goto(copied[0])
            await pages[0].get_by_role("button", name="Session 01").wait_for()
            await pages[0].get_by_role("button", name="iPad 01").wait_for()
            await tablet.close()
            await pump_until(lambda: not ui.roster.exists("iPad 01"))
            await chromium.close()
        monkeypatch.setattr(desktop.messagebox, "askyesno", lambda *args, **kwargs: False)
        ui.close()
        await pump_until(lambda: not ui.stopping)
        assert ui.worker and ui.worker.is_alive()
        monkeypatch.setattr(desktop.messagebox, "askyesno", lambda *args, **kwargs: True)
        ui.toggle.invoke()
        await pump_until(lambda: ui.worker is None)
        ui.toggle.invoke()
        await pump_until(lambda: ui.values["status"].get().endswith("Running"))
        assert ui.values["active"].get() == "0"
    finally:
        if ui.worker:
            ui.command("confirmed")
            await pump_until(lambda: ui.worker is None)
        root.destroy()
