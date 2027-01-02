"""Admission, dispatch and diagnostics shared by both WebSocket listeners."""

import asyncio
import logging
import time
from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, AsyncExitStack, asynccontextmanager
from http import HTTPStatus

from websockets.asyncio.server import Server, ServerConnection, serve
from websockets.exceptions import ConnectionClosed
from websockets.http11 import Request, Response
from websockets.typing import Origin

from . import __version__
from .classroom import Classroom
from .config import Config, Endpoint
from .protocol import BOOTSTRAP, VERSION, Fault, decode, identifier, validate_call
from .sessions import Sessions
from .transport import Connection, Traffic

log = logging.getLogger(__name__)
# Library debug logs contain frames and exception details supplied by peers.
wire_log = logging.Logger("wire")
wire_log.disabled = True


class Broker:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.traffic = Traffic()
        self.sessions = Sessions(cfg, self.traffic)
        self.classroom = Classroom(cfg)
        self.connections: set[Connection] = set()
        self.stopping = False

    async def dispatch(self, conn: Connection, raw: str, timestamp: float | None = None) -> None:
        now = time.monotonic() if timestamp is None else timestamp
        request_id = None
        notification = False
        first, conn.initial = conn.initial, False
        present = conn in self.classroom.active
        registration = False
        try:
            if conn.closing:
                return
            size = len(raw.encode())
            if not conn.admit(now, size):
                conn.abort("rate_limit")
                return
            msg = decode(raw)
            request_id = identifier(msg)
            method = msg.get("method")
            registration = method == "classroom.register"
            session = self.sessions.active.get(conn.session_id) if conn.session_id else None
            if session and (reason := session.expired(now)):
                if request_id and "method" in msg and msg.get("params", {}) == {"sessionId": session.id}:
                    conn.reject(request_id, -32013)
                self.sessions.close(session, reason)
                return
            limit = session.route.limit if session else BOOTSTRAP
            if not registration and ("result" in msg or "error" in msg):
                if present:
                    self.classroom.active.pop(conn)
                    conn.finish()
                    return
                if session and conn.role == "bridge" and request_id and (client := session.online("client")):
                    session.route.reply(client, msg, raw, now, self.cfg.max_message_bytes)
                return
            notification = "method" in msg and "id" not in msg
            if not notification:
                if request_id is None:
                    raise Fault(-32600)
                if request_id in conn.seen:
                    return
                if len(conn.seen) >= 65536:
                    conn.abort("request_id_limit")
                    return
                conn.seen.add(request_id)
            if registration or (
                isinstance(method, str) and (method.startswith("session.") or method == "bridge.hello")
            ):
                limit = BOOTSTRAP
            if size > limit:
                if notification:
                    conn.abort("message_size")
                    return
                raise Fault(-32017)
            if registration:
                if not first:
                    raise Fault(-32018)
                self.classroom.register(conn, msg, now)
                return
            if present:
                raise Fault(-32014)
            validate_call(msg, notification)
            if notification:
                if session and conn.role == "bridge" and (client := session.online("client")):
                    session.route.notify(client, msg, raw)
                return
            if conn.role == "client" and (
                (method == "session.create" and not session and VERSION in msg["params"]["versions"])
                or (
                    method == "session.pairing.renew" and session and msg["params"]["sessionId"] == session.id
                )
            ):
                try:
                    await self.cfg.check_advertisement()
                except ValueError:
                    log.warning("event=advertisement_rejected")
                    raise Fault(-32603) from None
                # DNS may yield. Recheck ownership, deadlines and capacity before mutating state.
                if conn.closing or self.stopping:
                    return
                now = time.monotonic() if timestamp is None else timestamp
                if session and not self.sessions.get(conn.session_id, now):
                    return
            if not session:
                self.sessions.bind(conn, msg, now)
                return
            if conn.role == "client" and len(session.route.pending) >= 32:
                raise Fault(-32017)
            if msg["method"].startswith("session."):
                self.sessions.control(session, conn, msg, now)
            elif conn.role != "client":
                raise Fault(-32014)
            elif (bridge := session.online("bridge")) is None or bridge.closing:
                raise Fault(-32020)
            else:
                session.route.request(bridge, msg, raw, now + self.cfg.timeout_seconds)
            session.idle = now + self.cfg.idle_timeout_seconds
        except Fault as fault:
            if not notification:
                conn.reject(request_id, fault.code)
            if present or (registration and not conn.session_id):
                self.classroom.active.pop(conn, None)
                conn.finish()

    def stats(self) -> dict[str, int]:
        sessions = self.sessions.active.values()
        paired = sum(bool(s.online("client") and s.online("bridge")) for s in sessions)
        waiting = sum("bridge" not in s.slots and s.online("client") is not None for s in sessions)
        registered = self.classroom.active
        browsers = sum(c.role == "client" for c in registered)
        ipads = len(registered) - browsers
        return dict(
            active=len(self.sessions.active),
            registered_browsers=browsers,
            registered_ipads=ipads,
            browsers=browsers + sum(s.online("client") is not None for s in sessions),
            bridges=ipads + sum(s.online("bridge") is not None for s in sessions),
            sockets=len(self.connections),
            waiting=waiting,
            paired=paired,
            disconnected=len(sessions) - paired - waiting,
            messages=self.traffic.messages,
            bytes=self.traffic.bytes,
            received=self.traffic.received,
            failed_pairing=self.traffic.failures,
        )

    async def maintain(self) -> None:
        report = time.monotonic() + 60
        while True:
            await asyncio.sleep(0.25)
            now = time.monotonic()
            self.sessions.sweep(now)
            if now >= report:
                log.info("event=statistics %s", " ".join(f"{k}={v}" for k, v in self.stats().items()))
                report = now + 60

    async def handle(self, socket: ServerConnection, role: str) -> None:
        if (
            self.stopping
            or sum(c.role == role for c in self.connections) >= self.cfg.connections_per_listener
        ):
            log.warning("event=connection_limit role=%s", role)
            await socket.close(1013)
            return
        conn = Connection(socket, role, self.cfg.queue_size, self.traffic)
        self.connections.add(conn)
        log.info("event=connected role=%s", role)
        writer = asyncio.create_task(conn.write(self.cfg.timeout_seconds))
        deadline = time.monotonic() + self.cfg.timeout_seconds
        try:
            while not conn.closing:
                timeout = (
                    None if conn.session_id or conn in self.classroom.active else deadline - time.monotonic()
                )
                if timeout is not None and timeout <= 0:
                    raise TimeoutError
                async with asyncio.timeout(timeout):
                    raw = await socket.recv()
                if not isinstance(raw, str):
                    await socket.close(1003)
                    break
                await self.dispatch(conn, raw)
                del raw
                # recv() and send() can finish synchronously under load.
                await asyncio.sleep(0)
            if not socket.transport.is_closing():
                await writer
        except TimeoutError:
            conn.abort("binding_timeout")
        except ConnectionClosed:
            pass
        except Exception as exc:
            log.error("event=handler_failure type=%s", type(exc).__name__)
            conn.abort("internal_error")
        finally:
            self.classroom.active.pop(conn, None)
            self.connections.remove(conn)
            self.sessions.disconnect(conn, time.monotonic())
            writer.cancel()
            await asyncio.gather(writer, return_exceptions=True)
            log.info("event=disconnected role=%s code=%s", role, socket.close_code)

    def listener(self, endpoint: Endpoint, role: str) -> AbstractAsyncContextManager[Server]:
        browser = role == "client"

        def check(socket: ServerConnection, request: Request) -> Response | None:
            if request.path != "/":
                return socket.respond(HTTPStatus.NOT_FOUND, "Unknown endpoint")
            if browser:
                host = request.headers.get_all("Host")
                port = socket.local_address[1]
                expected = Endpoint(endpoint.host, port, endpoint.ssl).authority
                allowed = {expected}
                if port == (443 if endpoint.ssl else 80):
                    allowed.add(expected.rsplit(":", 1)[0])
                if len(host) != 1 or host[0] not in allowed:
                    return socket.respond(HTTPStatus.FORBIDDEN, "Invalid Host")
            return None

        return serve(
            lambda ws: self.handle(ws, role),
            "127.0.0.1" if browser and endpoint.host == "localhost" else endpoint.host,
            endpoint.port,
            ssl=endpoint.ssl,
            origins=[Origin(o) for o in self.cfg.origins] if browser else [None],
            logger=wire_log,
            process_request=check,
            compression=None,
            server_header=None,
            open_timeout=self.cfg.timeout_seconds,
            close_timeout=2,
            ping_interval=20,
            ping_timeout=min(10, self.cfg.timeout_seconds),
            max_size=self.cfg.max_message_bytes,
            max_queue=4,
        )

    @asynccontextmanager
    async def running(self) -> AsyncIterator[tuple[int, int]]:
        await self.cfg.check_advertisement()
        log.info("event=classroom room=%s", self.cfg.room.key if self.cfg.room else self.cfg.classroom_status)
        if self.cfg.mode == "disabled":
            log.warning(
                "event=unencrypted tls=disabled browser=%s bridge=%s advertised=%s "
                "Unencrypted WS exposes credentials, programs and commands. Trusted LAN only.",
                self.cfg.browser.url,
                self.cfg.bridge.url,
                self.cfg.advertised,
            )
        async with AsyncExitStack() as stack:
            browser = await stack.enter_async_context(self.listener(self.cfg.browser, "client"))
            bridge = await stack.enter_async_context(self.listener(self.cfg.bridge, "bridge"))
            log.info(
                "event=started version=%s protocol=%s browser=%s bridge=%s advertised=%s tls=%s capacity=%d",
                __version__,
                VERSION,
                self.cfg.browser.url,
                self.cfg.bridge.url,
                self.cfg.advertised,
                self.cfg.mode,
                self.cfg.max_sessions,
            )
            maintenance = asyncio.create_task(self.maintain())
            try:
                yield browser.sockets[0].getsockname()[1], bridge.sockets[0].getsockname()[1]
            finally:
                self.stopping = True
                maintenance.cancel()
                await asyncio.gather(maintenance, return_exceptions=True)
                for session in list(self.sessions.active.values()):
                    self.sessions.close(session, "closed")
                for conn in self.connections:
                    conn.finish()
                # Let writers flush terminal notifications before server shutdown.
                if self.connections:
                    await asyncio.wait(
                        [asyncio.create_task(c.socket.wait_closed()) for c in self.connections], timeout=2
                    )
        log.info("event=stopped")
