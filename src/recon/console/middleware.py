"""What holds for every request: Host, Origin, the body's type and size, the session, headers."""

import logging
import traceback
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path

import sqlalchemy as sa
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers, MutableHeaders
from starlette.requests import ClientDisconnect, HTTPConnection
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from recon import store
from recon.console.errors import below_api, problem
from recon.identity import User, check_session

COOKIE = "recon_session"
VISITOR = "recon.visitor"  # the key in the scope
SIGN_IN = "/api/sign-in"

_MCP_HEADER = "MCP-Protocol-Version"
_ACTION_HEADER = "x-recon-action"
_MAX_BODY_BYTES = 65_536
_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
        "font-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'self'; "
        "frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
}

_log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Visitor:
    """Who is signed in, and the token of the session."""

    user: User
    token: str

    @property
    def actor(self) -> str:
        """The person as an actor of the audit log."""
        return f"user:{self.user.id}"


class Gate:
    """Checks every request in the order of the contract; answers pass through as they come."""

    def __init__(self, app: ASGIApp, *, engine: sa.Engine, hosts: Collection[str]) -> None:
        """Stand before `app`; `hosts` are the names under which the console can be asked."""
        self._app = app
        self._engine = engine
        self._hosts = hosts

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Answer one request, also when something unexpected goes wrong."""
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        started = False
        cache = "no-store" if below_api(scope["path"]) else "no-cache"
        # Some machines break answers with a length to what looks like MCP (F-21).
        no_length = "mcp" in scope["path"].lower().split("/") or _MCP_HEADER in Headers(scope=scope)

        async def send_with_headers(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                message.setdefault("headers", [])
                headers = MutableHeaders(scope=message)
                headers.update(_HEADERS)
                headers.setdefault("Cache-Control", cache)
                if no_length:
                    del headers["Content-Length"]
            await send(message)

        try:
            await self._handle(scope, receive, send_with_headers)
        except ClientDisconnect:
            return
        except Exception as error:
            # Here and not in Starlette's outermost layer, which adds no header and lets the
            # server print the whole error.
            _log.error("%r failed (%s)", scope["path"], where(error))
            if started:
                raise
            answer = problem(500, "internal", "Something unexpected went wrong in the console.")
            await answer(scope, receive, send_with_headers)

    async def _handle(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Refuse the request, or pass it on with its visitor."""
        headers = Headers(scope=scope)
        path = scope["path"]
        writes = below_api(path) and scope["method"] == "POST"

        hosts, origins = headers.getlist("host"), headers.getlist("origin")
        if len(hosts) != 1 or hosts[0] not in self._hosts:
            await problem(400, "host", "The console does not have this name.")(scope, receive, send)
            return
        if (origins or writes) and origins != [f"http://{hosts[0]}"]:
            message = "This request does not come from a page of the console."
            await problem(403, "origin", message)(scope, receive, send)
            return
        if writes:
            kind = headers.get("content-type", "").partition(";")[0].strip().lower()
            if kind != "application/json":
                answer = problem(415, "content_type", "The request must be JSON.")
                await answer(scope, receive, send)
                return
            body = await _read_body(receive)
            if body is None:
                await problem(413, "too_large", "The request is too large.")(scope, receive, send)
                return
            receive = _replay(body, receive)
        if below_api(path) and path != SIGN_IN:
            token = HTTPConnection(scope).cookies.get(COOKIE)
            touch = writes or headers.get(_ACTION_HEADER) == "1"
            visitor = await run_in_threadpool(self._visitor, token, touch) if token else None
            if visitor is None:
                answer = problem(401, "signed_out", "Please sign in.")
                await answer(scope, receive, send)
                return
            scope[VISITOR] = visitor
        await self._app(scope, receive, send)

    def _visitor(self, token: str, touch: bool) -> Visitor | None:
        """Whose session this is; only `touch` writes."""
        begin = store.write_session if touch else store.read_session
        with begin(self._engine) as session:
            user = check_session(session, token=token, touch=touch)
        return None if user is None else Visitor(user, token)


async def _read_body(receive: Receive) -> bytes | None:
    """The whole body, or `None` as soon as it is too large, whatever length was announced."""
    body = bytearray()
    while True:
        message = await receive()
        if message["type"] == "http.disconnect":
            raise ClientDisconnect
        body += message.get("body", b"")
        if len(body) > _MAX_BODY_BYTES:
            return None
        if not message.get("more_body", False):
            return bytes(body)


def _replay(body: bytes, receive: Receive) -> Receive:
    """Give a body that was read once more, and then what really comes."""
    given = False

    async def replay() -> Message:
        nonlocal given
        if given:
            return await receive()
        given = True
        return {"type": "http.request", "body": body, "more_body": False}

    return replay


def where(error: Exception) -> str:
    """The kind and place of an error; its text could have anything in it."""
    frames = traceback.extract_tb(error.__traceback__)
    return f"{type(error).__name__} at {Path(frames[-1].filename).name}:{frames[-1].lineno}"
