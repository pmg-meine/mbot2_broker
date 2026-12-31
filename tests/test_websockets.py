"""Exercise the actual listeners with independent simulated participants."""

import asyncio
import json
import logging
import socket
import time
from dataclasses import replace
from pathlib import Path

import pytest
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus
from websockets.typing import Origin

from mbot2_broker.broker import Broker
from mbot2_broker.config import RESOURCES, Config
from mbot2_broker.protocol import SCHEMAS, VERSION, encode


def fixture(name):
    return json.loads((Path(__file__).parent / "fixtures" / f"{name}.json").read_text(encoding="utf-8"))


def settings(*, lan=False, **overrides):
    data = json.loads((RESOURCES / "development.json").read_text())
    if lan:
        # Use the protocol's LAN advertisement with isolated loopback test sockets.
        data["tls"]["mode"] = "disabled"
        data["endpoints"]["bridge"]["advertised_endpoint"] = fixture("pairing-ws")["endpoint"]
    cfg = Config.parse(data)
    return replace(cfg, browser=replace(cfg.browser, port=0), bridge=replace(cfg.bridge, port=0), **overrides)


def browser(port, origin="http://localhost:8000"):
    return connect(f"ws://127.0.0.1:{port}", origin=origin, proxy=None)


def bridge(port):
    return connect(f"ws://127.0.0.1:{port}", proxy=None)


async def receive(ws):
    msg = json.loads(await asyncio.wait_for(ws.recv(), 3))
    SCHEMAS["message"].validate(msg)
    return msg


async def call(ws, rid, method, **params):
    await ws.send(encode(id=rid, method=method, params=params))
    reply = await receive(ws)
    assert reply["id"] == rid
    if "result" in reply:
        SCHEMAS[method + ".result"].validate(reply["result"])
    return reply


async def create(ws):
    return (await call(ws, "create", "session.create", versions=[VERSION]))["result"]


async def join(ws, binding, rid="join"):
    return await call(
        ws,
        rid,
        "session.join",
        versions=[VERSION],
        sessionId=binding["sessionId"],
        pairingToken=binding["pairing"]["pairingToken"],
    )


async def pair(ports):
    client, peer = await asyncio.gather(browser(ports[0]), bridge(ports[1]))
    binding = await create(client)
    other = (await join(peer, binding))["result"]
    assert other["resumeToken"] != binding["resumeToken"]
    assert (await receive(client))["params"]["state"] == "joined"
    return client, peer, binding, other


async def forward(sender, receiver, msg):
    raw = json.dumps(msg, ensure_ascii=False, indent=1)
    await sender.send(raw)
    assert await asyncio.wait_for(receiver.recv(), 3) == raw


async def hello(client, peer, rid="hello"):
    req, resp = [s["message"] for s in fixture("upload-confirmed")[:2]]
    await forward(client, peer, dict(req, id=rid))
    await forward(peer, client, dict(resp, id=rid))


@pytest.mark.parametrize("name", ["pairing", "resume", "resume-ws", "termination"])
async def test_shared_scenarios(name):
    """Replay the upstream trace, substituting only live credentials and clocks."""
    broker = Broker(settings(lan=name == "resume-ws", lifetime_seconds=3600))
    async with broker.running() as ports:
        sockets = {"client": await browser(ports[0]), "bridge": await bridge(ports[1])}
        replacements: dict[str, str] = {}
        for step in fixture(name):
            if "disconnect" in step:
                role = step["disconnect"]
                await sockets[role].close()
                sockets[role] = await bridge(ports[1])
                continue
            raw = json.dumps(step["message"])
            for sample, actual in replacements.items():
                raw = raw.replace(sample, actual)
            if step["from"] == "broker":
                actual = await receive(sockets[step["to"]])
                expected = json.loads(raw)
                if "result" in actual:
                    for part in ("result", "pairing"):
                        a, e = actual["result"], expected["result"]
                        if part == "pairing":
                            if "pairing" not in a:
                                continue
                            a, e = a[part], e[part]
                            SCHEMAS["pairing"].validate(a)
                            if name == "resume-ws":
                                assert a["endpoint"] == e["endpoint"]
                        for key in ("sessionId", "pairingToken", "resumeToken", "endpoint", "expiresIn"):
                            if key in e:
                                if key == "endpoint":
                                    assert a[key] == broker.cfg.advertised
                                elif key == "expiresIn":
                                    assert 0 < a[key] <= 3600
                                elif key in ("pairingToken", "resumeToken") or e[key] == "room-7":
                                    replacements[e[key]] = a[key]
                                else:
                                    assert e[key] == a[key]
                                e[key] = a[key]
                assert actual == expected
            elif step["to"] == "broker":
                await sockets[step["from"]].send(raw)
            else:
                await forward(sockets[step["from"]], sockets[step["to"]], json.loads(raw))
    assert not broker.sessions.active and not broker.connections


@pytest.mark.parametrize("name", ["monitor", "upload-confirmed"])
async def test_application_traces(name, caplog):
    caplog.set_level(logging.DEBUG, logger="mbot2_broker")
    async with Broker(settings()).running() as ports:
        client, peer, binding, _ = await pair(ports)
        sockets = {"client": client, "bridge": peer}
        for step in fixture(name):
            msg = step["message"]
            if msg.get("method") == "program.upload":
                msg["params"]["source"] = "print('PRIVATE_PROGRAM')"
            if msg.get("method") == "console.output":
                msg["params"]["text"] = "PRIVATE_OUTPUT"
            await forward(sockets[step["from"]], sockets[step["to"]], msg)
    for secret in (
        "PRIVATE_PROGRAM",
        "PRIVATE_OUTPUT",
        binding["resumeToken"],
        binding["pairing"]["pairingToken"],
    ):
        assert secret not in caplog.text


async def test_isolation_and_slow_consumer(monkeypatch):
    broker = Broker(settings(lan=True, queue_size=4))
    async with broker.running() as ports:
        pairs = await asyncio.gather(*(pair(ports) for _ in range(40)))
        assert len({p[2]["sessionId"] for p in pairs}) == 40
        assert broker.stats()["paired"] == 40
        assert (await call(await browser(ports[0]), "cap", "session.create", versions=[VERSION]))["error"][
            "code"
        ] == -32017
        await asyncio.gather(*(hello(c, b) for c, b, *_ in pairs))

        async def route(i, rid):
            c, b, *_ = pairs[i]
            await forward(
                c, b, dict(jsonrpc="2.0", id=rid, method="robot.connect", params=dict(robotId=f"bot{i}"))
            )
            await forward(
                b, c, dict(jsonrpc="2.0", id=rid, result=dict(robotId=f"bot{i}", connectionId=f"link{i}"))
            )
            await forward(
                b,
                c,
                dict(
                    jsonrpc="2.0",
                    method="console.output",
                    params=dict(subscriptionId="s", droppedBytes=0, text=f"student {i}"),
                ),
            )

        await asyncio.gather(*(route(i, "same") for i in range(40)))
        c, b, binding, _ = pairs[0]
        await call(c, "end", "session.close", sessionId=binding["sessionId"])
        assert (await receive(b))["method"] == "session.closed"
        # Stall only one server-side writer deterministically, irrespective of OS buffers.
        _, slow, info, _ = pairs[1]
        victim = broker.sessions.active[info["sessionId"]].online("client")
        assert victim

        async def stalled(*args, **kwargs):
            await asyncio.Event().wait()

        monkeypatch.setattr(victim.socket, "send", stalled)
        for i in range(10):
            await slow.send(
                encode(method="console.output", params=dict(subscriptionId="s", text=str(i), droppedBytes=0))
            )
        await asyncio.wait_for(asyncio.gather(*(route(i, "still") for i in range(2, 40))), 5)
        assert (await receive(slow))["params"]["state"] == "offline"
        assert broker.stats()["paired"] == 38
        assert broker.stats()["messages"] >= 40 * 5 + 38 * 3


async def test_both_roles_resume_no_replay():
    broker = Broker(settings())
    async with broker.running() as ports:
        c, b, client, peer = await pair(ports)
        sid = client["sessionId"]
        await hello(c, b)
        upload = next(
            s["message"]
            for s in fixture("upload-confirmed")
            if s["message"].get("method") == "program.upload"
        )
        await forward(c, b, upload)
        await c.close()
        assert (await receive(b))["params"]["state"] == "offline"
        c = await browser(ports[0])
        params = dict(sessionId=sid, role="client", resumeToken=client["resumeToken"], versions=[VERSION])
        assert (await call(c, "new", "session.resume", **params))["result"]["resumeToken"] != params[
            "resumeToken"
        ]
        assert (await receive(b))["params"]["state"] == "resumed"
        await b.send(encode(id=upload["id"], result={}))
        assert (await call(c, "early", "robot.getStatus"))["error"]["code"] == -32018
        await hello(c, b, "again")
        await c.send(json.dumps(upload))
        await forward(c, b, dict(jsonrpc="2.0", method="bridge.ping", id="fresh", params={}))
        await b.close()
        assert (await receive(c))["params"]["state"] == "offline"
        assert (await call(c, "lost", "bridge.ping"))["error"]["code"] == -32020
        b = await bridge(ports[1])
        params.update(role="bridge", resumeToken=peer["resumeToken"])
        other = await bridge(ports[1])
        replies = await asyncio.gather(*(call(ws, "resume", "session.resume", **params) for ws in (b, other)))
        assert sum("result" in r for r in replies) == 1
        assert (await receive(c))["params"]["state"] == "resumed"
        b = (b, other)["result" in replies[1]]
        await hello(c, b, "back")
        assert (await call(c, "end", "session.leave", sessionId=sid))["result"] == {}
        for ws in (c, b):
            assert (await receive(ws))["params"]["reason"] == "clientLeft"
        assert (await call(await bridge(ports[1]), "bad", "session.resume", **params))["error"][
            "code"
        ] == -32014


async def test_handshake_permissions_and_limits():
    async with Broker(settings(lan=True, max_message_bytes=8192)).running() as ports:
        for origin in (None, "null", "https://bad.example", "http://localhost:8001"):
            with pytest.raises(InvalidStatus):
                await browser(ports[0], origin)
        with pytest.raises(InvalidStatus):
            await browser(ports[1])
        with pytest.raises(InvalidStatus):
            await connect(
                f"ws://bad.example:{ports[0]}",
                origin=Origin("http://localhost:8000"),
                host="127.0.0.1",
                proxy=None,
            )
        async with bridge(ports[1]) as b:
            assert (await call(b, "a", "session.create", versions=[VERSION]))["error"]["code"] == -32014
        async with browser(ports[0]) as c:
            await c.send("{")
            assert (await receive(c))["error"]["code"] == -32700
            assert (await call(c, "b", "session.create", versions=["9.0.0"]))["error"]["code"] == -32001
            assert (await call(c, "c", "session.create", versions=[]))["error"]["code"] == -32602
            assert (await call(c, "d", "unknown"))["error"]["code"] == -32601
            assert (await call(c, "e", "session.create", versions=["a" * 4096]))["error"]["code"] == -32017
            await c.send("x" * 8193)
            with pytest.raises(ConnectionClosed):
                await c.recv()
            assert c.close_code == 1009


async def test_join_race_renewal_expiry_and_limits():
    broker = Broker(settings(lan=True, failed_attempts_per_minute=3))
    async with broker.running() as ports:
        c = await browser(ports[0])
        info = await create(c)
        sid = info["sessionId"]
        a, b = await asyncio.gather(bridge(ports[1]), bridge(ports[1]))
        session = broker.sessions.active[sid]
        session.pairing_deadline = time.monotonic()
        assert (await join(a, info, "expired"))["error"]["code"] == -32012
        info.update((await call(c, "renew", "session.pairing.renew", sessionId=sid))["result"])
        results = await asyncio.gather(join(a, info), join(b, info))
        assert sorted(r.get("error", {}).get("code", 0) for r in results) == [-32012, 0]
        assert (await receive(c))["params"]["state"] == "joined"
        assert (await call(c, "busy", "session.pairing.renew", sessionId=sid))["error"]["code"] == -32018
        assert (await call(c, "cross", "session.close", sessionId="wrong"))["error"]["code"] == -32014
        loser = (a, b)["result" in results[0]]
        assert (await join(loser, info, "replay"))["error"]["code"] == -32012
        assert (await join(loser, info, "limited"))["error"]["code"] == -32017
        assert broker.stats()["failed_pairing"] == 3


async def test_correlation_and_expiration():
    broker = Broker(settings())
    async with broker.running() as ports:
        c, b, info, _ = await pair(ports)
        await hello(c, b)
        await b.send(
            encode(method="session.closed", params=dict(sessionId=info["sessionId"], reason="closed"))
        )
        await b.send(encode(id="create", result={}))
        await c.send(encode(id="wrong", method="robot.getStatus", params={}))
        assert (await receive(b))["id"] == "wrong"
        await b.send(encode(id="wrong", result={}))
        assert (await receive(c))["error"]["code"] == -32603
        for i in range(32):
            await forward(c, b, dict(id=str(i), jsonrpc="2.0", method="bridge.ping", params={}))
        assert (await call(c, "over", "bridge.ping"))["error"]["code"] == -32017
        await b.close()
        assert (await receive(c))["params"]["state"] == "offline"
        broker.sessions.sweep(time.monotonic() + 61)
        assert (await receive(c))["params"]["reason"] == "graceElapsed"
        assert not broker.sessions.active


async def test_real_tls_and_san_validation(tmp_path, monkeypatch):
    import ssl
    from datetime import datetime, timedelta, timezone
    from ipaddress import ip_address

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "Test")])
    now = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName(
                [x509.DNSName("broker.local"), x509.IPAddress(ip_address("127.0.0.1"))]
            ),
            False,
        )
        .sign(key, hashes.SHA256())
    )
    pem = tmp_path / "cert.pem"
    private = tmp_path / "key.pem"
    pem.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    private.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
    )
    data = json.loads((RESOURCES / "development.json").read_text())
    data["endpoints"]["bridge"]["advertised_endpoint"] = "wss://broker.local:8766"
    mock_dns(monkeypatch, ["192.168.1.23"])
    data["tls"] = dict(
        mode="direct",
        certificate=str(pem),
        private_key=str(private),
        browser_certificate=str(pem),
        browser_private_key=str(private),
    )
    cfg = Config.parse(data)
    cfg = replace(cfg, browser=replace(cfg.browser, port=0), bridge=replace(cfg.bridge, port=0))
    context = ssl.create_default_context(cafile=str(pem))
    async with Broker(cfg).running() as (bp, ip):
        async with connect(
            f"wss://127.0.0.1:{bp}", origin=Origin(cfg.origins[0]), ssl=context, proxy=None
        ) as c:
            info = await create(c)
            assert info["pairing"]["endpoint"] == "wss://broker.local:8766"
            with pytest.raises(ssl.SSLCertVerificationError):
                await connect(f"wss://wrong.local:{ip}", host="127.0.0.1", ssl=context, proxy=None)
            async with connect(f"wss://broker.local:{ip}", host="127.0.0.1", ssl=context, proxy=None) as b:
                assert "result" in await join(b, info)
    data["endpoints"]["bridge"]["advertised_endpoint"] = "wss://wrong.local:8766"
    with pytest.raises(ValueError, match="SAN"):
        Config.parse(data)
    data["tls"] = dict(mode="proxy", browser_certificate=str(pem), browser_private_key=str(private))
    cfg = Config.parse(data)
    assert cfg.browser.ssl and cfg.bridge.ssl is None
    data["endpoints"]["bridge"]["host"] = "0.0.0.0"
    with pytest.raises(ValueError, match="loopback"):
        Config.parse(data)


async def test_shutdown_delivers_close_even_with_small_queues():
    broker = Broker(settings(queue_size=1))
    async with broker.running() as ports:
        client, peer, *_ = await pair(ports)
    for ws in (client, peer):
        assert (await receive(ws))["params"]["reason"] == "closed"
        assert ws.close_code == 1000
    assert not broker.connections
    assert not broker.sessions.active


async def test_occupied_slots_and_bridge_replacement():
    async with Broker(settings()).running() as ports:
        client, peer, binding, bridge_info = await pair(ports)
        sid = binding["sessionId"]
        assert (await call(peer, "no", "session.close", sessionId=sid))["error"]["code"] == -32014
        replacement = await bridge(ports[1])
        params = dict(
            versions=[VERSION], sessionId=sid, role="bridge", resumeToken=bridge_info["resumeToken"]
        )
        assert (await call(replacement, "take", "session.resume", **params))["error"]["code"] == -32018
        assert (await call(peer, "leave", "session.leave", sessionId=sid))["result"] == {}
        assert (await receive(client))["params"]["state"] == "left"
        assert (await call(replacement, "old", "session.resume", **params))["error"]["code"] == -32014
        binding.update((await call(client, "new", "session.pairing.renew", sessionId=sid))["result"])
        assert "result" in await join(replacement, binding)
        assert (await receive(client))["params"]["state"] == "joined"
        await hello(client, replacement)


async def test_negotiation_timeouts_and_late_responses():
    broker = Broker(settings())
    async with broker.running() as ports:
        c, b, *_ = await pair(ports)
        req, resp = [s["message"] for s in fixture("upload-confirmed")[:2]]
        req["params"]["versions"] = ["2.0.0"]
        assert (await call(c, "bad", "bridge.hello", **req["params"]))["error"]["code"] == -32001
        req["params"]["versions"] = [VERSION]
        req["params"]["limits"]["maxMessageBytes"] = 4096
        await forward(c, b, req)
        resp["result"]["capabilities"] = {"features": [], "maxProgramBytes": 0, "languages": []}
        await forward(b, c, resp)
        assert (await call(c, "again", "bridge.hello", **req["params"]))["error"]["code"] == -32018
        assert (await call(c, "denied", "robot.scan.start"))["error"]["code"] == -32002
        assert (await call(c, "oversize", "program.upload", source="ä" * 2048))["error"]["code"] == -32017
        await forward(c, b, dict(jsonrpc="2.0", method="bridge.ping", id="pending", params={}))
        broker.sessions.sweep(time.monotonic() + 11)
        assert (await receive(c))["error"]["code"] == -32015
        await b.send(encode(id="pending", result={}))
        await forward(
            b, c, dict(jsonrpc="2.0", method="bridge.bluetoothChanged", params=dict(bluetooth="off"))
        )


async def test_listener_quota_and_unbound_timeout():
    broker = Broker(settings(max_sessions=1, connections_per_listener=1, timeout_seconds=1))
    async with broker.running() as ports:
        first = await browser(ports[0])
        second = await browser(ports[0])
        await asyncio.wait_for(second.wait_closed(), 2)
        assert second.close_code == 1013
        await asyncio.wait_for(first.wait_closed(), 3)
        assert not broker.sessions.active


def mock_dns(monkeypatch, addresses):
    loop = asyncio.get_running_loop()
    resolve = loop.getaddrinfo

    async def lookup(host, port, **kwargs):
        if host not in ("broker.local", "room1.school.example", "broker.school.example"):
            return await resolve(host, port, **kwargs)
        return [
            (socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))
            for ip in addresses
        ]

    monkeypatch.setattr(loop, "getaddrinfo", lookup)


@pytest.mark.parametrize("case", fixture("connections")[:7])
async def test_shared_dns_policy(monkeypatch, case):
    # The remaining upstream cases test the iPad's outbound peer and port checks.
    mock_dns(monkeypatch, case["resolved"])
    cfg = settings(lan=case["endpoint"].startswith("ws:"), advertised=case["endpoint"])
    if case["allowed"]:
        await cfg.check_advertisement()
    else:
        with pytest.raises(ValueError):
            await cfg.check_advertisement()


async def test_dns_rechecked_at_creation_and_renewal(monkeypatch, caplog):
    answers = ["10.2.3.4"]
    mock_dns(monkeypatch, answers)
    endpoint = "ws://Broker.Local:8766"
    broker = Broker(settings(lan=True, advertised=endpoint))
    async with broker.running() as ports:
        client = await browser(ports[0])
        answers.append("8.8.8.8")
        assert (await call(client, "bad", "session.create", versions=[VERSION]))["error"]["code"] == -32603
        assert not broker.sessions.active
        answers.pop()
        binding = await create(client)
        assert binding["pairing"]["endpoint"] == endpoint
        answers.clear()
        params = dict(sessionId=binding["sessionId"])
        assert (await call(client, "badrenew", "session.pairing.renew", **params))["error"]["code"] == -32603
        answers.append("fd00::4")
        renewed = (await call(client, "renew", "session.pairing.renew", **params))["result"]["pairing"]
        assert renewed["endpoint"] == endpoint
        assert renewed["pairingToken"] != binding["pairing"]["pairingToken"]
        assert "Unencrypted" in caplog.text
        assert "browser=ws://127.0.0.1" in caplog.text and "bridge=ws://127.0.0.1" in caplog.text
        for secret in (binding["resumeToken"], binding["pairing"]["pairingToken"], renewed["pairingToken"]):
            assert secret not in caplog.text


async def test_trusted_lan_toolbox_origin_and_host():
    data = json.loads((RESOURCES / "trusted-lan.json").read_text())
    cfg = Config.parse(data)
    cfg = replace(
        cfg, browser=replace(cfg.browser, port=0), bridge=replace(cfg.bridge, host="127.0.0.1", port=0)
    )
    origin = Origin("https://pmg-meine.github.io")
    async with Broker(cfg).running() as (bp, ip):
        with pytest.raises(InvalidStatus):
            await browser(bp, origin + ".example")
        with pytest.raises(InvalidStatus):
            await connect(f"ws://localhost:{bp}", origin=origin, host="127.0.0.1", proxy=None)
        async with browser(bp, origin) as client, bridge(ip) as peer:
            binding = await create(client)
            SCHEMAS["pairing"].validate(binding["pairing"])
            assert binding["pairing"]["endpoint"] == cfg.advertised
            assert "result" in await join(peer, binding)
            assert (await receive(client))["params"]["state"] == "joined"
            await hello(client, peer)
