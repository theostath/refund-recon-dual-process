"""The page behind `recon eval label --browser`: one sentence, its evidence and three answers.

It listens on this machine only. The address has a token behind `#`, which no request and no log
repeats; without it nothing can be read or answered. The page is as blind as the terminal: what it
gets says nothing about which sentences have a planted mistake.
"""

import json
import secrets
import socket
import webbrowser
from collections.abc import Callable, Mapping
from contextlib import closing
from functools import partial
from pathlib import Path
from threading import Lock
from typing import Any, Final, get_args

import uvicorn
from pydantic import ValidationError
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from recon.evaluation_base import EvaluationError
from recon.evaluation_judge import Audit, read_audit, save_label
from recon.guardrails import clean_text
from recon.hallucinations import Label

_HOST: Final = "127.0.0.1"
_MAX_BODY_BYTES: Final = 10_000
_FOLDER: Final = Path(__file__).with_name("label_files")
FILES: Final[Mapping[str, tuple[str, str]]] = {
    "/": ("index.html", "text/html"),
    "/page.css": ("page.css", "text/css"),
    "/page.js": ("page.js", "text/javascript"),
}
_HEADERS: Final = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; "
    "connect-src 'self'; img-src data:; base-uri 'none'; form-action 'none'; "
    "frame-ancestors 'none'",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}

type States = Mapping[tuple[str, str], Mapping[str, Any]]


def create_page(path: Path, states: States, *, token: str) -> Starlette:
    """The app for the audit in `path`; `states` has the evidence of each explanation."""
    lock = Lock()  # so that of two clicks one is refused

    def file(request: Request) -> Response:
        """One of the page's own files, which hold no data."""
        name, kind = FILES[request.url.path]
        return Response((_FOLDER / name).read_bytes(), media_type=kind, headers=_HEADERS)

    def allowed(request: Request) -> bool:
        """Whether the request comes from the page that was opened."""
        sent = request.headers.get("X-Label-Token", "")
        return secrets.compare_digest(sent.encode(), token.encode())

    def show(request: Request) -> Response:
        """The first sentence without a label, and its evidence."""
        if not allowed(request):
            return _refusal(403, "Open the address that the terminal shows.")
        try:
            return JSONResponse(_next(_read(path), states), headers=_HEADERS)
        except (EvaluationError, ValidationError, OSError, ValueError):
            return _refusal(500, "The file with the labels cannot be read.")

    async def take(request: Request) -> Response:
        """Save the answer to the sentence that is shown."""
        if not allowed(request):
            return _refusal(403, "Open the address that the terminal shows.")
        body = b""
        async for piece in request.stream():
            body += piece
            if len(body) > _MAX_BODY_BYTES:
                return _refusal(413, "The answer is too long.")
        found = _answer(body)
        if found is None:
            return _refusal(400, "This is no answer.")
        # Not awaited on purpose: the file is small, and nobody else waits for this server.
        with lock:
            return _save(path, *found)

    return Starlette(
        routes=[
            *(Route(name, file) for name in FILES),
            Route("/next", show),
            Route("/label", take, methods=["POST"]),
        ],
        middleware=[Middleware(TrustedHostMiddleware, allowed_hosts=[_HOST, "localhost"])],
    )


def _refusal(status: int, message: str) -> Response:
    """An answer that says what is wrong, without a value or a path."""
    return JSONResponse({"message": message}, status, headers=_HEADERS)


def _read(path: Path) -> Audit:
    """The audit as the file has it now."""
    audit = read_audit(path)
    if audit is None:
        raise EvaluationError("the file with the labels of the audit is gone")
    return audit


def _first_open(audit: Audit) -> int | None:
    """The index of the first sentence without a label."""
    return next((n for n, one in enumerate(audit.sentences) if one.label is None), None)


def _next(audit: Audit, states: States) -> dict[str, Any]:
    """What the page shows now. Only this leaves the program, so no mark is in it."""
    index = _first_open(audit)
    found: dict[str, Any] = {
        "place": None if index is None else index + 1,
        "size": len(audit.sentences),
        "labelled": sum(one.label is not None for one in audit.sentences),
    }
    if index is not None:
        one = audit.sentences[index]
        evidence = _cleaned(states[one.run_id, one.case_id])
        found |= {"text": clean_text(one.text), "evidence": evidence}
    return found


def _cleaned(value: Any) -> Any:  # noqa: ANN401 - JSON
    """The same JSON without invisible characters."""
    if isinstance(value, str):
        return clean_text(value)
    if isinstance(value, Mapping):
        return {name: _cleaned(item) for name, item in value.items()}
    if isinstance(value, list | tuple):
        return [_cleaned(item) for item in value]
    return value


def _answer(body: bytes) -> tuple[int, Label] | None:
    """The place and the label in a request, if it has just that."""
    try:
        found = json.loads(body)
    except (ValueError, RecursionError):
        return None
    if not isinstance(found, dict) or found.keys() != {"place", "label"}:
        return None
    place, label = found["place"], found["label"]
    if type(place) is not int or not isinstance(label, str) or label not in get_args(Label):
        return None
    return place, label  # type: ignore[return-value]


def _save(path: Path, place: int, label: Label) -> Response:
    """Add the label if its sentence is still the one that is shown."""
    try:
        audit = _read(path)
        index = _first_open(audit)
        if index is None or index + 1 != place:
            return _refusal(409, "This sentence already has an answer.")
        save_label(path, audit.sentences[index].id, label)
    except (EvaluationError, ValidationError, OSError, ValueError):
        return _refusal(500, "The answer could not be saved.")
    return JSONResponse({"saved": place}, headers=_HEADERS)


def open_page(path: Path, states: States) -> None:
    """Serve the page and open it in the browser, until Ctrl+C."""
    token = secrets.token_urlsafe(32)

    def ready(port: int) -> None:
        """Say where the page is, which also helps if no browser opens."""
        address = f"http://{_HOST}:{port}/#{token}"
        print(f"The page for labelling: {address}", flush=True)
        print("Every answer is saved at once. Label in one window only.", flush=True)
        print("Ctrl+C here ends the page.", flush=True)
        webbrowser.open(address)

    _serve(create_page(path, states, token=token), 0, ready)


class _Server(uvicorn.Server):
    """A server that does something once it answers."""

    ready: Callable[[], None]

    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        """Start, and then tell."""
        await super().startup(sockets)
        self.ready()


def _serve(app: Starlette, port: int, ready: Callable[[int], None]) -> None:
    """Serve on this machine; port 0 takes a free one."""
    with closing(socket.create_server((_HOST, port))) as listener:
        config = uvicorn.Config(
            app,
            lifespan="off",
            log_config=None,
            access_log=False,
            proxy_headers=False,
            server_header=False,
            timeout_graceful_shutdown=2,
        )
        server = _Server(config)
        server.ready = partial(ready, listener.getsockname()[1])
        server.run(sockets=[listener])
