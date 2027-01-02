"""Strict JSON-RPC profile. Resolve all 0.2.0 schema references offline."""

import json
import math
import re
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
from referencing import Registry, Resource

VERSION = "0.2.0"
BOOTSTRAP = 4096
Message = dict[str, Any]
ERRORS = {
    -32700: "Parse error",
    -32600: "Invalid request",
    -32601: "Unknown method",
    -32602: "Invalid parameters",
    -32603: "Internal error",
    -32001: "Unsupported protocol version",
    -32002: "Unsupported capability",
    -32012: "Invalid pairing credential",
    -32013: "Session expired",
    -32014: "Unauthorized",
    -32015: "Peer timeout",
    -32017: "Resource limit",
    -32018: "Invalid state",
    -32020: "Peer unavailable",
    -32021: "School or room mismatch",
    -32022: "Classroom unavailable",
}


class Fault(Exception):
    def __init__(self, code: int):
        self.code = code
        super().__init__(ERRORS[code])


def _schemas() -> tuple[dict[str, Draft202012Validator], set[str], set[str], Registry]:
    docs = [
        json.loads(p.read_text(encoding="utf-8")) for p in (Path(__file__).parent / "schemas").rglob("*.json")
    ]
    registry = Registry().with_resources((d["$id"], Resource.from_contents(d)) for d in docs)
    validators = {}
    for doc in docs:
        uri = doc["$id"]
        for name in doc.get("$defs", {}):
            if name in ("bridgeEndpoint", "browserEndpoint") or name.endswith((".params", ".result")):
                validators[name] = Draft202012Validator({"$ref": f"{uri}#/$defs/{name}"}, registry=registry)
        if uri.endswith("/registration-v1.json"):
            validators["registration"] = Draft202012Validator(doc, registry=registry)
        if uri.endswith("/pairing-v1.json"):
            validators["pairing"] = Draft202012Validator(doc, registry=registry)
        if uri.endswith("/error.json"):
            validators["error"] = Draft202012Validator(doc, registry=registry)
        if uri.endswith("/message.json"):
            validators["message"] = Draft202012Validator(doc, registry=registry)
            requests, events = [
                {item["properties"]["method"]["const"] for item in kind["oneOf"]} for kind in doc["oneOf"][:2]
            ]
    return validators, requests, events, registry


SCHEMAS, REQUESTS, EVENTS, REGISTRY = _schemas()


def _object(pairs: list[tuple[str, Any]]) -> Message:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate key")
    return obj


def _check(value: Any, depth: int = 0) -> None:
    if isinstance(value, (dict, list)):
        if depth >= 16:
            raise ValueError("Too deeply nested")
        if isinstance(value, dict):
            for key, child in value.items():
                key.encode()
                _check(child, depth + 1)
        else:
            for child in value:
                _check(child, depth + 1)
    elif isinstance(value, str):
        value.encode()
    elif isinstance(value, float) and not math.isfinite(value):
        raise ValueError("Non-finite number")


def decode(raw: str) -> Message:
    try:
        msg = json.loads(raw, object_pairs_hook=_object)
        _check(msg)
    except (ValueError, RecursionError, OverflowError):
        raise Fault(-32700) from None
    if not isinstance(msg, dict):
        raise Fault(-32600)
    return msg


def identifier(msg: Message) -> str | None:
    value = msg.get("id")
    return value if isinstance(value, str) and re.fullmatch("[a-zA-Z0-9_-]{1,128}", value) else None


def validate_call(msg: Message, notification: bool) -> None:
    expected = {"jsonrpc", "method", "params"}
    if not notification:
        expected.add("id")
    method = msg.get("method")
    if msg.keys() != expected or msg.get("jsonrpc") != "2.0" or not isinstance(method, str):
        raise Fault(-32600)
    if method not in (EVENTS if notification else REQUESTS):
        raise Fault(-32601)
    if not SCHEMAS[method + ".params"].is_valid(msg["params"]):
        raise Fault(-32602)
    if method == "console.output" and len(msg["params"]["text"].encode()) > 4096:
        raise Fault(-32017)


def valid_reply(msg: Message, method: str) -> bool:
    field = "error" if "error" in msg else "result"
    schema = SCHEMAS["error" if field == "error" else method + ".result"]
    return msg.keys() == {"jsonrpc", "id", field} and msg["jsonrpc"] == "2.0" and schema.is_valid(msg[field])


def encode(**fields: Any) -> str:
    return json.dumps({"jsonrpc": "2.0", **fields}, separators=(",", ":"))
