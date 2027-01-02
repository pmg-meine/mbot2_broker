"""Shared classroom v1 fixtures, native QR decoding and real WebSocket presence."""

import asyncio
import io
import json
import socket
import subprocess
import sys
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

import psutil
import pytest
import zxingcpp
from PIL import Image
from websockets.asyncio.client import ClientConnection
from test_websockets import bridge, browser, call, create, fixture, forward, hello, join, pair, receive

from mbot2_broker.broker import Broker
from mbot2_broker.config import RESOURCES, Config
from mbot2_broker.monitoring import Monitor
from mbot2_broker.protocol import REQUESTS, SCHEMAS, Fault, decode
from mbot2_broker.runtime import monitored_broker
from mbot2_broker.school import AmbiguousRooms


def shared(name):
    return fixture("classroom/" + name)


def school_data():
    return json.loads((RESOURCES / "school.json").read_text())


def interfaces(*ips):
    return patch.object(
        psutil,
        "net_if_addrs",
        return_value={
            "fake": [
                SimpleNamespace(address=ip, family=socket.AF_INET6 if ":" in ip else socket.AF_INET)
                for ip in ips
            ]
        },
    )


def mutate(value, case):
    *parts, last = case["path"][1:].split("/")
    for key in parts:
        value = value[int(key) if isinstance(value, list) else key]
    value[int(last) if isinstance(value, list) else last] = case["value"]


@pytest.mark.parametrize("case", shared("selection")["interfaces"])
def test_room_selection(case):
    data = school_data()
    assert data["schools"] == [shared("school-v1")]
    with interfaces(*case["addresses"]):
        matches = case["matches"]
        if len(matches) > 1:
            with pytest.raises(AmbiguousRooms) as exc:
                Config.parse(data)
            assert [r.id for r in exc.value.rooms] == matches
            cfg = Config.parse(data, "school-demo/room-b")
            assert cfg.room and cfg.room.id == "room-b"
        else:
            cfg = Config.parse(data)
        assert cfg.browser.url == "ws://127.0.0.1:8765"
        if matches:
            room = data["schools"][0]["classrooms"][int(matches[-1] == "room-b")]
            assert cfg.room and cfg.room.id == room["id"]
            assert cfg.bridge.url == cfg.advertised == room["broker"]
        else:
            assert not cfg.room and "no matching" in cfg.classroom_status
            assert cfg.bridge.host == "127.0.0.1"
        with pytest.raises(ValueError):
            Config.parse(data, "school-demo/unknown")


def test_schools_and_legacy():
    legacy = json.loads((RESOURCES / "development.json").read_text())
    with patch.object(psutil, "net_if_addrs", side_effect=AssertionError):
        assert Config.parse(legacy).room is None
    data = school_data()
    with interfaces("10.10.1.20"):
        with pytest.raises(ValueError):
            Config.parse(data, "school-demo/room-b")
        data["schools"].append(dict(shared("school-v1"), id="another-school"))
        with pytest.raises(AmbiguousRooms):
            Config.parse(data)
        cfg = Config.parse(data, "another-school/room-a")
        assert cfg.room
        assert json.loads(cfg.room.profile) == data["schools"][1]
        data["schools"][1]["id"] = "school-demo"
        data["schools"][1]["name"] = "Second school"
        with pytest.raises(ValueError, match="Duplicate"):
            Config.parse(data)
        data["schools"] = []
        with pytest.raises(ValueError):
            Config.parse(data)


def test_different_ports_require_selection_and_no_downgrade():
    data = school_data()
    rooms = data["schools"][0]["classrooms"]
    rooms[1].update(name=rooms[0]["name"], broker="ws://10.10.1.20:9001")
    with interfaces("10.10.1.20"):
        with pytest.raises(AmbiguousRooms):
            Config.parse(data)
        cfg = Config.parse(data, "school-demo/room-b")
        assert cfg.bridge.port == 9001 and cfg.advertised == rooms[1]["broker"]
        for bind in ["0.0.0.0", "10.10.1.21"]:
            data["endpoints"]["bridge"]["host"] = bind
            with pytest.raises(ValueError):
                Config.parse(data)
        data["endpoints"]["bridge"]["host"] = "127.0.0.1"
        rooms[1]["broker"] = "wss://10.10.1.21:8766"
        with pytest.raises(ValueError):
            Config.parse(data)


async def test_room_dns_checks(certificate):
    data = school_data()
    cert, key = map(str, certificate)
    data["tls"] = dict(
        mode="direct", certificate=cert, private_key=key, browser_certificate=cert, browser_private_key=key
    )
    data["endpoints"]["bridge"]["advertised_endpoint"] = "wss://broker.local:8766"
    rooms = data["schools"][0]["classrooms"]
    rooms[0]["broker"] = "wss://broker.local:8766"
    rooms[1]["broker"] = "wss://10.10.1.21:8766"
    with interfaces("10.10.1.20"), patch("socket.getaddrinfo") as resolve:
        good = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.10.1.20", 8766))
        bad = (*good[:4], ("203.0.113.1", 8766))
        for answers in ([], [good, bad]):
            resolve.return_value = answers
            with pytest.raises(ValueError):
                Config.parse(data)
        resolve.return_value = [good, good]
        cfg = Config.parse(data)
        assert cfg.bridge.ssl and cfg.bridge.host == "10.10.1.20"
        assert cfg.advertised == "wss://broker.local:8766"
        await cfg.check_advertisement()
        resolve.return_value = [(*good[:4], ("10.10.1.21", 8766))]
        with pytest.raises(ValueError, match="selected room address"):
            await cfg.check_advertisement()


@pytest.mark.parametrize("case", shared("invalid-schools"), ids=lambda c: c["case"])
def test_rejected_profiles(case):
    if "raw" in case:
        with pytest.raises(Fault):
            decode(case["raw"])
        return
    data = school_data()
    mutate(data["schools"][0], case)
    with interfaces(), pytest.raises(ValueError):
        Config.parse(data)


def test_school_qr_and_replacement():
    data = school_data()
    school = data["schools"][0]
    with interfaces("10.10.1.20"):
        for changed in (False, True):
            if changed:
                school["classrooms"][1]["broker"] = "ws://10.10.1.33:8766"
                school["name"] = "Übungsschule"
            room = Config.parse(data).room
            assert room
            code = zxingcpp.read_barcode(Image.open(io.BytesIO(room.qr_png())))
            assert (
                code and code.bytes == json.dumps(school, ensure_ascii=False, separators=(",", ":")).encode()
            )
            assert decode(code.bytes.decode()) == school
            assert school["id"] == "school-demo"
        school["classrooms"] = [
            dict(id=str(n), name="Ä" * 100, broker=f"ws://10.10.1.{n}:8766") for n in range(1, 12)
        ]
        with pytest.raises(ValueError, match="2048"):
            Config.parse(data)


def test_school_cli(tmp_path):
    def run(*args):
        return subprocess.run(
            [sys.executable, "-m", "mbot2_broker", "config", *args],
            capture_output=True,
            text=True,
            cwd=tmp_path,
        )

    assert run("generate", "--school").returncode == 2
    template = run("generate", "--school", "--tls-mode", "disabled").stdout
    assert json.loads(template) == school_data()
    path = tmp_path / "school.json"
    path.write_text(template)
    assert run("validate", "--config", path).returncode == 0
    assert run("validate", "--config", path, "--room", "other/room").returncode == 2
    path.write_text(template.replace('"version": 1', '"version": 2, "version": 1'))
    assert run("validate", "--config", path).returncode == 2


@pytest.fixture
def classroom(unused_tcp_port_factory):
    with interfaces("10.10.1.20"):
        cfg = Config.parse(school_data())
    # Keep every real listener on isolated loopback ports.
    return replace(
        cfg,
        browser=replace(cfg.browser, port=unused_tcp_port_factory()),
        bridge=replace(cfg.bridge, host="127.0.0.1", port=unused_tcp_port_factory()),
        dashboard=replace(cfg.dashboard, port=unused_tcp_port_factory()),
        timeout_seconds=1,
    )


async def exchange(ws, request):
    await ws.send(json.dumps(request))
    response = decode(await asyncio.wait_for(ws.recv(), 3))
    SCHEMAS["registration"].validate(response)
    assert response["id"] == request["id"]
    return response


async def register(ws, kind):
    request, expected = shared(kind)
    assert await exchange(ws, request) == expected


async def eventually(condition):
    async with asyncio.timeout(6):
        while not condition():
            await asyncio.sleep(0.01)


@pytest.mark.parametrize("case", shared("failures"), ids=lambda c: c["case"])
async def test_registration_failures(classroom, case):
    state = case.get("state")
    if state == "legacy":
        assert "classroom.register" not in REQUESTS
        return
    if state == "unavailable":
        classroom = replace(classroom, room=None)
    broker = Broker(replace(classroom, registrations_per_listener=1))
    async with broker.running() as (bp, ip):
        ws = await (browser(bp) if case["listener"] == "browser" else bridge(ip))
        if state == "registered":
            await register(ws, "browser" if case["listener"] == "browser" else "ipad")
        if state == "full":
            await register(await bridge(ip), "ipad")
        reply = await exchange(ws, case["request"])
        assert reply["error"]["code"] == case["response"]["error"]["code"]
        assert "school-demo" not in json.dumps(reply)
        await asyncio.wait_for(ws.wait_closed(), 3)
        assert len(broker.classroom.active) == int(state == "full")
        assert not broker.sessions.active


@pytest.mark.parametrize("case", shared("invalid-registration"), ids=lambda c: c["case"])
async def test_invalid_registration(classroom, case):
    data = shared(case["source"])
    mutate(data, case)
    broker = Broker(classroom)
    async with broker.running() as (bp, ip):
        ws = await (browser(bp) if case["source"] == "browser" else bridge(ip))
        response = await exchange(ws, data[0])
        if case["path"].startswith("/0/"):
            assert response["error"]["code"] == -32602 and not broker.classroom.active
        else:
            assert response == shared(case["source"])[1] and response != data[1]


async def test_boundaries_and_dashboard_rotation(classroom):
    async with monitored_broker(classroom) as dashboard:
        monitor = dashboard.monitor
        broker = monitor.broker
        c, b = await asyncio.gather(browser(classroom.browser.port), bridge(classroom.bridge.port))
        await register(c, "browser")
        await register(b, "ipad")
        snap = await monitor.sample()
        assert snap["classroom"] == classroom.classroom_status
        assert snap["registered_browsers"] == snap["registered_ipads"] == 1
        assert "Demo-Students" not in json.dumps(snap)
        assert not snap["active"] and snap["messages"] == 0
        dashboard.rotate()
        await c.send(json.dumps(shared("browser")[0]))  # duplicate RPC ID is ignored
        await asyncio.sleep(classroom.timeout_seconds + 0.2)
        assert len(broker.classroom.active) == 2
        assert await (await c.ping()) >= 0
        await c.close()
        await b.close()
        await eventually(lambda: not broker.classroom.active)
        x, y, info, _ = await pair((classroom.browser.port, classroom.bridge.port))
        for ws, kind in ((x, "browser"), (y, "ipad")):
            reply = await exchange(ws, dict(shared(kind)[0], id="late"))
            assert reply["error"]["code"] == -32018
        await hello(x, y)
        assert (await call(x, "status", "session.getStatus", sessionId=info["sessionId"]))["result"]
        assert not broker.classroom.active
        newcomer = await browser(classroom.browser.port)
        await newcomer.send("bad")
        assert (await receive(newcomer))["error"]["code"] == -32700
        assert (await exchange(newcomer, shared("browser")[0]))["error"]["code"] == -32018
        await newcomer.wait_closed()


async def test_missing_pong_cleanup(classroom, monkeypatch):
    from mbot2_broker import broker as module
    from websockets.frames import Opcode

    real_serve = module.serve

    def accelerated(*args, **kwargs):
        assert kwargs["ping_interval"] <= 20 and kwargs["ping_timeout"] <= 10
        kwargs.update(ping_interval=0.1, ping_timeout=0.2)
        return real_serve(*args, **kwargs)

    monkeypatch.setattr(module, "serve", accelerated)
    broker = Broker(classroom)
    async with broker.running() as (_, ip):
        ws = await bridge(ip)
        send = ws.protocol.send_frame
        monkeypatch.setattr(
            ws.protocol, "send_frame", lambda frame: None if frame.opcode == Opcode.PONG else send(frame)
        )
        await register(ws, "ipad")
        assert len(broker.classroom.active) == 1
        await eventually(lambda: not broker.classroom.active)
        await asyncio.wait_for(ws.wait_closed(), 3)


async def test_classroom_late_start_handoff_and_recovery(classroom):
    """50 independent clients retry across late startup and restart on the same ports."""
    classroom = replace(classroom, max_sessions=2, timeout_seconds=4)
    ports = classroom.browser.port, classroom.bridge.port
    failed: set[int] = set()
    live = {}

    async def simulate(index):
        kind = "browser" if index % 2 == 0 else "ipad"
        while True:
            try:
                async with browser(ports[0]) if kind == "browser" else bridge(ports[1]) as ws:
                    await register(ws, kind)
                    live[index] = ws
                    await ws.wait_closed()
            except ConnectionRefusedError:
                failed.add(index)
            finally:
                live.pop(index, None)
            await asyncio.sleep(0.1)  # shortened client backoff for this test

    async with asyncio.TaskGroup() as group, asyncio.timeout(20):
        clients = {i: group.create_task(simulate(i)) for i in range(50)}
        await eventually(lambda: len(failed) == 50)
        broker = Broker(classroom)
        monitor = Monitor(broker)
        async with broker.running():
            await eventually(lambda: len(live) == 50)
            snap = await monitor.sample()
            assert snap["registered_browsers"] == snap["registered_ipads"] == 25
            assert len({s["name"] for s in snap["presence"]}) == 50
            assert not snap["sessions"]
            wrong = await bridge(ports[1])
            req = shared("ipad")[0]
            req["params"]["roomId"] = "room-b"
            assert (await exchange(wrong, req))["error"]["code"] == -32021
            await wrong.wait_closed()
            for index in range(4):
                clients.pop(index).cancel()
            await eventually(lambda: len(broker.classroom.active) == 46)
            browsers = await asyncio.gather(browser(ports[0]), browser(ports[0]))
            bindings = await asyncio.gather(*(create(c) for c in browsers))
            snap = await monitor.sample()
            assert snap["waiting"] == 2 and snap["browsers"] == 25 and snap["bridges"] == 23
            peers = await asyncio.gather(bridge(ports[1]), bridge(ports[1]))
            for c, b, binding in zip(browsers, peers, bindings):
                assert "result" in await join(b, binding)
                await receive(c)
                await hello(c, b)
            snap = await monitor.sample()
            assert snap["paired"] == 2 and snap["browsers"] == snap["bridges"] == 25
            assert len(snap["presence"]) + len(snap["sessions"]) == 48
            await asyncio.gather(
                *(
                    forward(
                        b,
                        c,
                        dict(
                            jsonrpc="2.0",
                            method="console.output",
                            params=dict(subscriptionId="s", droppedBytes=0, text=f"private {i}"),
                        ),
                    )
                    for i, (b, c) in enumerate(zip(peers, browsers))
                )
            )
            await peers[0].close()
            await receive(browsers[0])
            assert broker.stats()["disconnected"] == 1 and broker.stats()["bridges"] == 24
            await call(browsers[0], "end", "session.close", sessionId=bindings[0]["sessionId"])
            for index in range(2):
                clients[index] = group.create_task(simulate(index))
            await eventually(lambda: len(live) == 48)
            assert broker.stats()["paired"] == 1
        assert not broker.connections and not broker.sessions.active and not broker.classroom.active
        await eventually(lambda: not live)
        for index in (2, 3):
            clients[index] = group.create_task(simulate(index))
        restarted = Broker(classroom)
        async with restarted.running():
            await eventually(lambda: len(live) == 50)
            snap = await Monitor(restarted).sample()
            assert snap["registered_browsers"] == snap["registered_ipads"] == 25
            assert not snap["sessions"] and snap["messages"] == 0
            for client in clients.values():
                client.cancel()
            await eventually(lambda: not restarted.classroom.active and not restarted.connections)


@pytest.mark.parametrize("scenario", shared("lifecycle"), ids=lambda s: s["case"])
async def test_shared_roster_counts(classroom, scenario):
    """Check classroom row/client counts at the numbered hardware trace checkpoints."""
    from contextlib import AsyncExitStack
    from mbot2_broker.protocol import VERSION

    ports = classroom.browser.port, classroom.bridge.port
    presence: dict[str, ClientConnection] = {}
    async with AsyncExitStack() as stack:
        broker = Broker(classroom)
        await stack.enter_async_context(broker.running())
        for event, rows, clients in scenario["events"]:
            if event == "restart":
                await stack.aclose()
                presence.clear()
                broker = Broker(classroom)
                await stack.enter_async_context(broker.running())
            elif event == "recoveryEnded":
                assert not broker.sessions.active
            elif isinstance(event, str):
                kind, action = event.split(".")
                if action == "register":
                    ws = await (browser(ports[0]) if kind == "browser" else bridge(ports[1]))
                    await register(ws, kind)
                    presence[kind] = ws
                else:
                    ws = presence.pop(kind)
                    if action == "stale":
                        ws.transport.abort()
                    else:
                        await ws.close()
            elif event in (2, 4):
                c = await browser(ports[0])
                info = await create(c)
                if event == 4:
                    renewed = await call(c, "renew", "session.pairing.renew", sessionId=info["sessionId"])
                    info["pairing"] = renewed["result"]["pairing"]
            elif event == 9:
                b = await bridge(ports[1])
                binding = (await join(b, info))["result"]
                await receive(c)
                await hello(c, b)
            elif event == 11:
                await b.close()
                await receive(c)
            elif event == 12:
                await call(b, "leave", "session.leave", sessionId=info["sessionId"])
                await receive(c)
            elif event == 15:
                await call(c, "close", "session.close", sessionId=info["sessionId"])
                await receive(c)
            elif event == 20:
                b = await bridge(ports[1])
                await call(
                    b,
                    "resume",
                    "session.resume",
                    versions=[VERSION],
                    role="bridge",
                    sessionId=info["sessionId"],
                    resumeToken=binding["resumeToken"],
                )
                await receive(c)
                await hello(c, b, "again")
            else:
                pytest.fail(f"Unknown checkpoint {event}")
            await eventually(lambda: len(broker.classroom.active) == len(presence))
            snapshot = await Monitor(broker).sample()
            assert len(snapshot["presence"]) + len(snapshot["sessions"]) == rows
            assert snapshot["browsers"] + snapshot["bridges"] == clients
