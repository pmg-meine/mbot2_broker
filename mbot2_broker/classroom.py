"""Classroom v1 presence is bound to the connection, independent of hardware sessions."""

from dataclasses import dataclass

from .config import Config
from .protocol import SCHEMAS, Fault, Message, encode
from .transport import Connection


@dataclass(frozen=True)
class Presence:
    label: str
    created: float


class Classroom:
    def __init__(self, config: Config):
        self.room = config.room
        self.limit = config.registrations_per_listener
        self.active: dict[Connection, Presence] = {}
        self.sequence = {"browser": 0, "ipad": 0}

    def register(self, conn: Connection, msg: Message, now: float) -> None:
        if msg.keys() != {"jsonrpc", "id", "method", "params"} or msg["jsonrpc"] != "2.0":
            raise Fault(-32600)
        params = msg["params"]
        if not isinstance(params, dict) or type(params.get("version")) is not int:
            raise Fault(-32602)
        if params["version"] != 1:
            raise Fault(-32001)
        if not SCHEMAS["registration"].is_valid(msg):
            raise Fault(-32602)
        kind = params["kind"]
        if kind != ("browser" if conn.role == "client" else "ipad"):
            raise Fault(-32014)
        room = self.room
        if not room:
            raise Fault(-32022)
        if kind == "ipad" and (params["schoolId"], params["roomId"]) != (room.school_id, room.id):
            raise Fault(-32021)
        if sum(c.role == conn.role for c in self.active) >= self.limit:
            raise Fault(-32017)
        self.sequence[kind] += 1
        label = "Browser" if kind == "browser" else "iPad"
        self.active[conn] = Presence(f"{label} {self.sequence[kind]:02d}", now)
        result = dict(version=1, schoolId=room.school_id, roomId=room.id, roomName=room.name)
        conn.send(encode(id=msg["id"], result=result))
