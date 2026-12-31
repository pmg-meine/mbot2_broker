import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from mbot2_broker.broker import Broker
from mbot2_broker.config import RESOURCES, Config, advertised_host
from mbot2_broker.protocol import SCHEMAS, VERSION, Fault, decode, encode
from mbot2_broker.transport import Connection


@pytest.fixture
def data():
    return json.loads((RESOURCES / "development.json").read_text())


@pytest.mark.parametrize(
    "endpoint",
    [
        "ws://public.example:8766/",
        "wss://localhost:8766",
        "wss://a.localhost:1",
        "wss://127.1:8766",
        "wss://0x7f.0.0.1:1",
        "wss://2130706433:1",
        "wss://[::1]:8766",
        "wss://[::ffff:7f00:1]:8766",
        "wss://[fe80::a]:1",
        "wss://0.0.0.0:1",
        "wss://239.1.1.1:2",
        "wss://169.254.1.1:1",
        "wss://broker.local:0",
        "wss://broker.local:65536",
        "wss://broker.local",
        "wss://user@broker.local:8766",
        "wss://broker.local:8766/",
        "wss://broker.local:8766?token=foo",
    ],
)
def test_bad_advertisement(endpoint):
    with pytest.raises(ValueError):
        advertised_host(endpoint)


@pytest.mark.parametrize("host", ["room.local", "192.168.10.11", "[fd12::1]"])
def test_advertisement(host):
    assert advertised_host(f"wss://{host}:8766") == host.strip("[]")


@pytest.mark.parametrize(
    "group,key,value",
    [
        ("sessions", "max_sessions", 0),
        ("sessions", "lifetime_seconds", 86401),
        ("sessions", "reconnect_timeout_seconds", 601),
        ("limits", "queue_size", 0),
        ("limits", "connections_per_listener", 39),
        ("limits", "timeout_seconds", False),
        ("pairing", "token_lifetime_seconds", 121),
        ("logging", "level", "LOGALL"),
        ("tls", "mode", "direct"),
        ("tls", "mode", "off"),
        ("limits", "typo", 1),
    ],
)
def test_config_validation(data, group, key, value):
    data[group][key] = value
    with pytest.raises(ValueError):
        Config.parse(data)


@pytest.mark.parametrize(
    "key,value",
    [
        ("host", "0.0.0.0"),
        ("port", 8766),
        ("allowed_origins", ["*"]),
        ("allowed_origins", ["http://example.org"]),
        ("allowed_origins", ["https://example.org/path"]),
        ("allowed_origins", []),
    ],
)
def test_browser_restrictions(data, key, value):
    data["endpoints"]["browser"][key] = value
    with pytest.raises(ValueError):
        Config.parse(data)


def test_no_cleartext_lan(data):
    data["endpoints"]["bridge"]["host"] = "0.0.0.0"
    with pytest.raises(ValueError):
        Config.parse(data)


@pytest.mark.parametrize(
    "raw",
    [
        "[]",
        "true",
        "{}{}",
        "\ufeff{}",
        '{"x":0,"x":1}',
        r'{"u":"\ud800"}',
        '{"f":NaN}',
        '{"f":1e9999}',
        '{"x":' + 16 * "[" + 16 * "]" + "}",
    ],
)
def test_strict_json(raw):
    with pytest.raises(Fault):
        decode(raw)


async def test_credential_lifecycle_and_absolute_deadlines(data):
    broker = Broker(Config.parse(data))

    def connection(role):
        return Connection(Mock(), role, 16, broker.traffic)

    async def rpc(c, now, rid, method, **params):
        await broker.dispatch(c, encode(id=rid, method=method, params=params), now)
        return decode(c.outbox.get_nowait()[0])

    c, b = connection("client"), connection("bridge")
    info = (await rpc(c, 0, "a", "session.create", versions=[VERSION]))["result"]
    sid = info["sessionId"]
    old = info["pairing"]["pairingToken"]
    assert len({old, info["resumeToken"], sid}) == 3 and min(map(len, [old, info["resumeToken"], sid])) >= 22
    new = (await rpc(c, 20, "b", "session.pairing.renew", sessionId=sid))["result"]["pairing"]["pairingToken"]
    assert new != old
    for rid, key, now in [("bad", "X" * 43, 20), ("old", old, 21), ("late", new, 140)]:
        reply = await rpc(b, now, rid, "session.join", versions=[VERSION], sessionId=sid, pairingToken=key)
        assert reply["error"]["code"] == -32012
    broker.sessions.sweep(3620)
    assert c.closing and not broker.sessions.active
    assert decode(c.outbox.get_nowait()[0])["params"]["reason"] == "expired"


def test_cli(data, tmp_path):
    def run(*args):
        return subprocess.run(
            [sys.executable, "-m", "mbot2_broker", *args], capture_output=True, text=True, cwd=tmp_path
        )

    assert run("--version").returncode == 0
    assert run("run", "--unexpected").returncode == 2
    path = tmp_path / "local.json"
    assert json.loads(run("config", "generate").stdout) == data
    lan = json.loads(run("config", "generate", "--tls-mode", "disabled").stdout)
    assert lan == json.loads((RESOURCES / "trusted-lan.json").read_text())
    cfg = Config.parse(lan)
    assert cfg.browser.url == "ws://127.0.0.1:8765"
    assert cfg.bridge.url == cfg.advertised == "ws://192.168.1.23:8766"
    assert cfg.mode == "disabled"
    path.write_text(json.dumps(lan))
    assert run("config", "validate", "--config", path).returncode == 0
    path.write_text(json.dumps(data))
    assert run("config", "validate", "--config", path).returncode == 0
    data["endpoints"]["bridge"]["host"] = "0.0.0.0"
    path.write_text(json.dumps(data))
    assert run("--config", path, "config", "validate").returncode == 2
    path.write_text("invalid json")
    assert run("config", "validate", "--config", path).returncode != 0


async def test_creation_rate_and_lifetime(data):
    data["sessions"].update(max_sessions=1, lifetime_seconds=10)
    broker = Broker(Config.parse(data))
    for now in (0, 10, 20, 60):
        client = Connection(Mock(), "client", 16, broker.traffic)
        await broker.dispatch(
            client, encode(id="start", method="session.create", params=dict(versions=[VERSION])), now
        )
        item = client.outbox.get_nowait()
        assert item
        reply = decode(item[0])
        if now == 20:
            assert reply["error"]["code"] == -32017
        else:
            assert reply["result"]["pairing"]["expiresIn"] == 10
            assert reply["result"]["expiresIn"] == 10


def test_examples_match_config_schema():
    from jsonschema import Draft202012Validator

    from mbot2_broker.config import SCHEMA

    for path in (Path(__file__).resolve().parents[1] / "examples").glob("*.json"):
        data = json.loads(path.read_text())
        Draft202012Validator(SCHEMA).validate(data)
        advertised_host(data["endpoints"]["bridge"]["advertised_endpoint"])


@pytest.mark.parametrize("role", ["browser", "bridge"])
def test_shared_endpoint_policy(role):
    cases = json.loads((Path(__file__).parent / "fixtures/endpoints.json").read_text())
    for endpoint, allowed in cases[role].items():
        if role == "browser":
            assert SCHEMAS["browserEndpoint"].is_valid(endpoint) == allowed, endpoint
        elif allowed:
            assert advertised_host(endpoint)
        else:
            with pytest.raises(ValueError):
                advertised_host(endpoint)


@pytest.mark.parametrize(
    "mode,scheme", [("direct", "ws"), ("proxy", "ws"), ("development", "ws"), ("disabled", "wss")]
)
def test_transport_mismatch(data, mode, scheme):
    data["tls"]["mode"] = mode
    data["endpoints"]["bridge"]["advertised_endpoint"] = f"{scheme}://192.168.1.23:8766"
    with pytest.raises(ValueError, match="requires an advertised"):
        Config.parse(data)


def test_lan_requires_explicit_opt_in(data):
    data["endpoints"]["bridge"].update(host="0.0.0.0", advertised_endpoint="ws://10.2.3.4:8766")
    with pytest.raises(ValueError):
        Config.parse(data)
    data["tls"]["mode"] = "disabled"
    assert Config.parse(data).bridge.host == "0.0.0.0"
    data["tls"]["certificate"] = "unused.pem"
    with pytest.raises(ValueError):
        Config.parse(data)
    del data["tls"]["certificate"]
    data["endpoints"]["browser"]["host"] = "127.0.0.2"
    with pytest.raises(ValueError):
        Config.parse(data)
