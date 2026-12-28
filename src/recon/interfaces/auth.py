"""The gate before MCP and A2A: the token, the limit of requests, their size, and the trace."""

import logging
import math
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable
from typing import Final

from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers, MutableHeaders
from starlette.requests import ClientDisconnect
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from recon import store, tracing
from recon.clients import Interface, TokenRefused, authorize
from recon.console.app import Shared
from recon.console.errors import Answer
from recon.console.middleware import where

REQUESTS_PER_MINUTE: Final = 30
MAX_BODY_BYTES: Final = 65_536
TOKEN: Final = "recon.client_token"  # noqa: S105 - the key in the scope, not a token

_MINUTE = 60.0
# Codes of JSON-RPC.
_INVALID_REQUEST = -32600
_INTERNAL_ERROR = -32603

_log = logging.getLogger(__name__)


class RequestLimit:
    """Counts the requests of each client in the last minute; may be used from several threads."""

    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        """Start with nobody; the clock must never go back."""
        self._clock = clock
        self._lock = threading.Lock()
        # The times of each client's requests; who was counted last is at the end.
        self._counted: OrderedDict[str, deque[float]] = OrderedDict()

    def take(self, client_id: str) -> int | None:
        """Count a request, or give the whole seconds to wait and do not count it."""
        with self._lock:
            now = self._clock()
            self._forget_quiet(now)
            times = self._counted.setdefault(client_id, deque())
            while times and now - times[0] >= _MINUTE:
                times.popleft()
            if len(times) >= REQUESTS_PER_MINUTE:
                return math.ceil(_MINUTE - (now - times[0]))
            times.append(now)
            self._counted.move_to_end(client_id)
            return None

    def _forget_quiet(self, now: float) -> None:
        """Drop the clients without a request in the last minute, so that they take no memory."""
        while self._counted:
            client_id, times = next(iter(self._counted.items()))
            if now - times[-1] < _MINUTE:
                return
            del self._counted[client_id]


REQUESTS: Final = RequestLimit()


class ClientGate:
    """Lets a request through to the app of one interface if its client may make it now."""

    def __init__(self, app: ASGIApp, *, shared: Shared, interface: Interface) -> None:
        """Stand before `app`, which finds the token in `scope[TOKEN]`."""
        self._app = app
        self._engine = shared.engine
        self._interface: Interface = interface

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Refuse one request, or run it in a span of its own."""
        if scope["type"] != "http":
            raise RuntimeError("only HTTP requests can be checked")  # so nothing else gets past

        started = False

        async def send_without_length(message: Message) -> None:
            """Leave the length out, without which the server sends chunks (F-21)."""
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                message.setdefault("headers", [])
                del MutableHeaders(scope=message)["content-length"]
            await send(message)

        try:
            await self._handle(scope, receive, send_without_length)
        except ClientDisconnect:
            raise
        except Exception as error:
            if started:
                raise
            # Here, because the console's own answer to this has a length.
            _log.error("a request to %s failed (%s)", self._interface, where(error))
            message = "Something unexpected went wrong."
            answer = _refusal(500, "internal", message, number=_INTERNAL_ERROR)
            await answer(scope, receive, send_without_length)

    async def _handle(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Refuse the request, or pass it on with its token."""
        headers = Headers(scope=scope)
        token = _bearer_token(headers)
        try:
            client_id = await run_in_threadpool(self._client, token)
        except TokenRefused as error:
            answer = _refusal(401, "token", str(error), {"WWW-Authenticate": "Bearer"})
            await answer(scope, receive, send)
            return
        seconds = REQUESTS.take(client_id)
        if seconds is not None:
            message = f"This client has made {REQUESTS_PER_MINUTE} requests in the last minute."
            answer = _refusal(429, "rate", message, {"Retry-After": str(seconds)})
            await answer(scope, receive, send)
            return
        body = await _read_body(receive)
        if body is None:
            answer = _refusal(413, "too_large", "The request is too large.")
            await answer(scope, receive, send)
            return

        callers = headers.getlist("traceparent")
        with tracing.span(
            "outside.request",
            {"interface": self._interface, "client_id": client_id},
            link=callers[0] if len(callers) == 1 else "",
        ):
            await self._app({**scope, TOKEN: token}, _replay(body, receive), send)

    def _client(self, token: str | None) -> str:
        """The client whose token this is."""
        with store.read_session(self._engine) as session:
            return authorize(session, token=token, interface=self._interface).client_id


def _bearer_token(headers: Headers) -> str | None:
    """The token, if there is exactly one `Authorization` header and it is a bearer's."""
    sent = headers.getlist("authorization")
    if len(sent) != 1:
        return None
    kind, _, token = sent[0].partition(" ")
    return token.strip() if kind.lower() == "bearer" else None


def _refusal(
    status: int,
    code: str,
    message: str,
    headers: dict[str, str] | None = None,
    *,
    number: int = _INVALID_REQUEST,
) -> Answer:
    """A refusal that a client of either protocol reads as an error of JSON-RPC."""
    error = {"code": number, "message": message, "data": {"code": code}}
    return Answer({"jsonrpc": "2.0", "id": None, "error": error}, status, headers)


async def _read_body(receive: Receive) -> bytes | None:
    """The whole body, or `None` as soon as it is too large, whatever length was announced."""
    body = bytearray()
    while True:
        message = await receive()
        if message["type"] == "http.disconnect":
            raise ClientDisconnect
        body += message.get("body", b"")
        if len(body) > MAX_BODY_BYTES:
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
