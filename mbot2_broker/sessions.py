"""Single-event-loop session state. Credential checks and binding never yield."""

import logging
import math
import secrets
from collections import deque
from dataclasses import dataclass, field

from .config import Config
from .protocol import VERSION, Fault, Message, encode
from .routing import Route
from .transport import Connection, Traffic

log = logging.getLogger(__name__)


def token() -> str:
    return secrets.token_urlsafe(32)


@dataclass
class Slot:
    connection: Connection | None
    seen: set[str]
    secret: str = field(default_factory=token)
    deadline: float = math.inf

    def resume(self, conn: Connection, secret: str) -> None:
        if not secrets.compare_digest(self.secret, secret):
            raise Fault(-32014)
        if self.connection:
            raise Fault(-32018)
        if not self.seen.isdisjoint(conn.seen):
            raise Fault(-32018)
        self.seen.update(conn.seen)
        conn.seen = self.seen
        self.secret = token()
        self.deadline = math.inf
        self.connection = conn


@dataclass
class Session:
    cfg: Config
    slots: dict[str, Slot]
    expires: float
    idle: float
    number: int
    created: float
    traffic: Traffic = field(default_factory=Traffic)
    id: str = field(default_factory=token)
    pairing_token: str | None = None
    pairing_deadline: float = 0
    route: Route = field(default_factory=Route)

    def online(self, role: str) -> Connection | None:
        slot = self.slots.get(role)
        return slot.connection if slot else None

    def reset(self) -> None:
        self.pairing_token = None
        self.route = Route()
        for slot in self.slots.values():
            if slot.connection:
                slot.connection.generation += 1

    def info(self, now: float) -> Message:
        return dict(
            sessionId=self.id,
            version=VERSION,
            graceSeconds=self.cfg.reconnect_timeout_seconds,
            expiresIn=math.ceil(self.expires - now),
            maxMessageBytes=self.cfg.max_message_bytes,
        )

    def renew(self, now: float) -> Message:
        if "bridge" in self.slots:
            raise Fault(-32018)
        self.pairing_token = token()
        self.pairing_deadline = min(now + self.cfg.token_lifetime_seconds, self.expires)
        return dict(
            type="mbot2-pairing",
            version=1,
            sessionId=self.id,
            endpoint=self.cfg.advertised,
            pairingToken=self.pairing_token,
            expiresIn=math.ceil(self.pairing_deadline - now),
        )

    def changed(self, conn: Connection, state: str) -> None:
        if peer := self.online(conn.other):
            peer.send(
                encode(
                    method="session.participantChanged",
                    params=dict(sessionId=self.id, role=conn.role, state=state),
                )
            )

    def expired(self, now: float) -> str | None:
        if now >= self.pairing_deadline:
            self.pairing_token = None
        if now >= min(self.expires, self.idle):
            return "expired"
        if any(now >= slot.deadline for slot in self.slots.values()):
            return "graceElapsed"
        return None


class Sessions:
    def __init__(self, cfg: Config, traffic: Traffic):
        self.cfg = cfg
        self.traffic = traffic
        self.active: dict[str, Session] = {}
        self.next_number = 1
        self.creations: deque[float] = deque()
        self.failures: deque[float] = deque()

    def close(self, session: Session, reason: str) -> None:
        del self.active[session.id]
        session.reset()
        for slot in session.slots.values():
            if conn := slot.connection:
                conn.session_id = None
                conn.finish(encode(method="session.closed", params=dict(sessionId=session.id, reason=reason)))
        session.slots.clear()
        log.info("event=session_closed reason=%s", reason)

    def disconnect(self, conn: Connection, now: float) -> None:
        if conn.session_id:
            session = self.active[conn.session_id]
            slot = session.slots[conn.role]
            slot.connection = None
            slot.deadline = now + self.cfg.reconnect_timeout_seconds
            conn.session_id = None
            session.reset()
            session.traffic.last_activity = now
            session.changed(conn, "offline")

    def get(self, session_id: str | None, now: float) -> Session | None:
        session = self.active.get(session_id) if session_id else None
        if session and (reason := session.expired(now)):
            self.close(session, reason)
            return None
        return session

    def sweep(self, now: float) -> None:
        for sid in list(self.active):
            if (session := self.get(sid, now)) and (client := session.online("client")):
                session.route.expire(now, client)

    @staticmethod
    def check_rate(history: deque[float], maximum: int, now: float) -> None:
        while history and history[0] <= now - 60:
            history.popleft()
        if len(history) >= maximum:
            raise Fault(-32017)

    def authenticate(self, conn: Connection, method: str, params: Message, now: float) -> Session:
        self.check_rate(self.failures, self.cfg.failed_attempts_per_minute, now)
        if conn.failed_attempts >= 5:
            raise Fault(-32017)
        session = self.get(params["sessionId"], now)
        try:
            if method == "session.join":
                if (
                    not session
                    or not session.pairing_token
                    or not secrets.compare_digest(session.pairing_token, params["pairingToken"])
                ):
                    raise Fault(-32012)
                # The only operation that issues a token requires an online client
                # and an empty bridge slot. Loss and join both revoke it.
                session.pairing_token = None
                session.slots["bridge"] = Slot(conn, conn.seen)
            else:
                if not session or conn.role not in session.slots:
                    raise Fault(-32014)
                session.slots[conn.role].resume(conn, params["resumeToken"])
        except Fault:
            conn.failed_attempts += 1
            self.traffic.failures += 1
            self.failures.append(now)
            raise
        return session

    def bind(self, conn: Connection, msg: Message, now: float) -> None:
        method, params = msg["method"], msg["params"]
        if method not in ("session.create", "session.join", "session.resume"):
            raise Fault(-32014)
        if conn.role != {"session.create": "client", "session.join": "bridge"}.get(
            method, params.get("role")
        ):
            raise Fault(-32014)
        if VERSION not in params["versions"]:
            raise Fault(-32001)
        if method == "session.create":
            self.sweep(now)
            self.check_rate(self.creations, 2 * self.cfg.max_sessions, now)
            if len(self.active) >= self.cfg.max_sessions:
                raise Fault(-32017)
            self.creations.append(now)
            session = Session(
                self.cfg,
                {"client": Slot(conn, conn.seen)},
                now + self.cfg.lifetime_seconds,
                now + self.cfg.idle_timeout_seconds,
                self.next_number,
                now,
            )
            self.next_number += 1
            self.active[session.id] = session
        else:
            session = self.authenticate(conn, method, params, now)
        session.idle = now + self.cfg.idle_timeout_seconds
        conn.session_id = session.id
        conn.session_traffic = session.traffic
        session.traffic.last_activity = now
        result = session.info(now)
        result["resumeToken"] = session.slots[conn.role].secret
        if method == "session.create":
            result["pairing"] = session.renew(now)
        conn.send(encode(id=msg["id"], result=result))
        if method != "session.create":
            session.changed(conn, "joined" if method == "session.join" else "resumed")
        log.info("event=%s role=%s", method, conn.role)

    def control(self, session: Session, conn: Connection, msg: Message, now: float) -> None:
        method = msg["method"]
        if method in ("session.join", "session.create", "session.resume"):
            raise Fault(-32018)
        if msg["params"]["sessionId"] != session.id:
            raise Fault(-32014)
        result: Message = {}
        if method == "session.getStatus":
            result = session.info(now)
            for role in ("client", "bridge"):
                result[role] = (
                    "absent"
                    if role not in session.slots
                    else ("online" if session.online(role) else "offline")
                )
        elif method != "session.leave" and conn.role != "client":
            raise Fault(-32014)
        elif method == "session.pairing.renew":
            result["pairing"] = session.renew(now)
        session.traffic.last_activity = now
        conn.send(encode(id=msg["id"], result=result))
        if method == "session.close":
            self.close(session, "closed")
        elif method == "session.leave":
            if conn.role == "client":
                self.close(session, "clientLeft")
            else:
                session.reset()
                del session.slots["bridge"]
                conn.session_id = None
                conn.finish()
                session.changed(conn, "left")
