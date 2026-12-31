"""One generation of application traffic between a specific pair of sockets."""

from dataclasses import dataclass, field

from .protocol import BOOTSTRAP, VERSION, Fault, Message, valid_reply
from .transport import Connection


@dataclass
class Pending:
    method: str
    deadline: float


@dataclass
class Route:
    pending: dict[str, Pending] = field(default_factory=dict)
    limit: int = BOOTSTRAP
    ready: bool = False
    client_limit: int = BOOTSTRAP
    capabilities: Message = field(default_factory=dict)

    def request(self, bridge: Connection, msg: Message, raw: str, deadline: float) -> None:
        method, params = msg["method"], msg["params"]
        if method == "bridge.hello":
            if self.ready or self.pending:
                raise Fault(-32018)
            if params["versions"] != [VERSION]:
                raise Fault(-32001)
            self.client_limit = params["limits"]["maxMessageBytes"]
        elif not self.ready:
            raise Fault(-32018)
        else:
            # Status and cleanup remain possible after a capability change.
            feature = {
                "program.upload": "program.upload",
                "console.subscribe": "console",
                "robot.scan.start": "robot",
                "robot.connect": "robot",
            }.get(method)
            if feature and feature not in self.capabilities["features"]:
                raise Fault(-32002)
            if method == "program.upload":
                if params["language"] not in self.capabilities["languages"]:
                    raise Fault(-32002)
                if len(params["source"].encode()) > self.capabilities["maxProgramBytes"]:
                    raise Fault(-32017)
        self.pending[msg["id"]] = Pending(method, deadline)
        bridge.send(raw, routed=True)

    def reply(self, client: Connection, msg: Message, raw: str, now: float, maximum: int) -> None:
        request_id = msg["id"]
        call = self.pending.pop(request_id, None)
        if not call:
            return
        if now >= call.deadline:
            client.reject(request_id, -32015)
            return
        if len(raw.encode()) > self.limit:
            client.reject(request_id, -32017)
            return
        if (
            call.method == "bridge.hello"
            and isinstance(msg.get("result"), dict)
            and msg["result"].get("version") != VERSION
        ):
            client.reject(request_id, -32001)
            return
        if not valid_reply(msg, call.method):
            client.reject(request_id, -32603)
            return
        if "result" in msg and call.method == "bridge.hello":
            result = msg["result"]
            self.limit = min(maximum, self.client_limit, result["limits"]["maxMessageBytes"])
            self.capabilities = result["capabilities"]
            self.ready = True
        client.send(raw, routed=True)

    def notify(self, client: Connection, msg: Message, raw: str) -> None:
        if self.ready and not msg["method"].startswith("session."):
            if msg["method"] == "bridge.capabilitiesChanged":
                self.capabilities = msg["params"]
            client.send(raw, routed=True)

    def expire(self, now: float, client: Connection) -> None:
        for request_id, pending in list(self.pending.items()):
            if now >= pending.deadline:
                del self.pending[request_id]
                client.reject(request_id, -32015)
