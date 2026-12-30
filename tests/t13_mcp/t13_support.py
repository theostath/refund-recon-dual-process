"""A console with the MCP server, its clients and their owners, and what every answer must be."""

import contextlib
import itertools
import json
import os
import signal
import socket
import sys
import threading
import time
import uuid
from collections.abc import Callable, Collection, Iterable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any, get_args

import httpx2
import sqlalchemy as sa
import uvicorn
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.proto.trace.v1.trace_pb2 import Span
from starlette.testclient import TestClient
from t13_cases import MARKER, candidate, make_case

from recon import clients, identity, store
from recon.config import Settings
from recon.domain import CaseState, Reason, Scope
from recon.facts import compute_facts
from recon.models import choose_system2
from recon.telemetry import open_store, span_table
from recon.worker import running_worker

WORKER = Path(__file__).with_name("t13_worker.py")
DEADLINE = 60  # seconds; reached only by a failure
REQUEST_SECONDS = 20  # the longest that one request may take
PORT = 8000
COOKIE = "recon_session"
PASSWORD = "PASSWORD-of-everyone"
SECRETS = {
    "typesafe_api_key": "ts-SECRET-1111",
    "openrouter_api_key": "sk-or-SECRET-2222",
    "langfuse_public_key": "pk-SECRET-3333",
    "langfuse_secret_key": "sk-SECRET-4444",
}
CHEAP = identity.ScryptParams(2, 1, 1)
# `owner` has the clients unless a test says otherwise.
PEOPLE = {
    "viewer": "viewer",
    "operator": "operator",
    "owner": "operator",
    "approver": "approver",
    "senior_approver": "senior_approver",
    "admin": "admin",
}
SCOPES: tuple[str, ...] = get_args(Scope)
TOOLS = {
    "list_cases": ("cases:read", {}),
    "get_case": ("cases:read", {"case_id": "case-one"}),
    "start_investigation": (
        "investigations:create",
        {"case_id": "case-nowhere", "request_id": "harmless"},
    ),
    "get_investigation": ("investigations:read", {"handle": "f" * 64}),
    "cancel_investigation": ("investigations:create", {"handle": "f" * 64}),
    "get_report": ("reports:read", {}),
}  # each tool's scope, and arguments that change nothing
HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
    "MCP-Protocol-Version": "2025-11-25",
}


def wait_until(condition: Callable[[], object], what: str, seconds: float = DEADLINE) -> None:
    """Wait for a condition; running out of time is a failure."""
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, f"waited in vain for {what}"
        time.sleep(0.03)


def spellings(path: Path) -> list[str]:
    """How a path can appear in JSON or text."""
    text = str(path)
    return [text, text.replace("\\", "/"), text.replace("\\", "\\\\")]


def rpc(method: str, params: object = None, number: int | None = 1) -> dict[str, Any]:
    """A JSON-RPC request, or a notification without a number."""
    message: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
    if number is not None:
        message["id"] = number
    if params is not None:
        message["params"] = params
    return message


def calling(tool: str, **arguments: object) -> dict[str, Any]:
    """The request that calls a tool."""
    return rpc("tools/call", {"name": tool, "arguments": arguments})


# Answers


@dataclass(frozen=True)
class Result:
    """What a tool gave: a value, or an error."""

    body: dict[str, Any]
    is_error: bool

    @property
    def value(self) -> dict[str, Any]:
        """The value of a call that must have worked."""
        assert not self.is_error, self.body
        return self.body

    @property
    def error(self) -> dict[str, Any]:
        """The error of a call that must have failed."""
        assert self.is_error, self.body
        assert set(self.body) == {"error"}
        found: dict[str, Any] = self.body["error"]
        extra = {"conflict": {"state"}, "limit": {"limit"}}.get(found["code"], set())
        assert set(found) == {"code", "message"} | extra
        assert found["message"].strip()
        return found

    @property
    def code(self) -> str | None:
        """The error's code, or `None` if it worked."""
        return str(self.error["code"]) if self.is_error else None


def read_result(result: dict[str, Any]) -> Result:
    """The result of a `tools/call`, which must say the same in both places."""
    (block,) = result["content"]
    assert block["type"] == "text"
    assert json.loads(block["text"]) == result["structuredContent"]
    return Result(result["structuredContent"], result.get("isError", False))


def check_answer(response: httpx2.Response, forbidden: Iterable[str]) -> None:
    """What holds for every answer of the MCP server, whatever was asked."""
    # Python's HTTP client would need no length either way, but some machines need its absence.
    assert "content-length" not in response.headers, "F-21"
    assert "mcp-session-id" not in response.headers
    assert "set-cookie" not in response.headers
    kind = response.headers.get("content-type", "").split(";")[0]
    assert kind != "text/event-stream"
    check_text(response.text, forbidden)


def check_text(text: str, forbidden: Iterable[str]) -> None:
    """Nothing of the machine, the keys or what a person has written."""
    for secret in forbidden:
        assert secret not in text, f"an answer gives away {secret!r}"
    assert "Traceback" not in text


def refusal(response: httpx2.Response) -> tuple[int, str]:
    """Status and code of a refusal of the gate."""
    body = response.json()
    assert set(body) == {"jsonrpc", "id", "error"}
    assert (body["jsonrpc"], body["id"]) == ("2.0", None)
    assert body["error"]["code"] == -32600
    assert body["error"]["message"].strip()
    assert set(body["error"]["data"]) == {"code"}
    return response.status_code, body["error"]["data"]["code"]


# Clients


@dataclass(frozen=True)
class Agent:
    """An outside program with its token."""

    world: "World"
    client_id: str
    token: str | None

    def send(
        self,
        content: object = None,
        *,
        method: str = "POST",
        path: str = "/mcp",
        headers: dict[str, str | None] | None = None,
    ) -> httpx2.Response:
        """Send one HTTP request, by default a harmless one. A header that is `None` is left out."""
        sent: dict[str, str | None] = dict(HEADERS)
        if self.token is not None:
            sent["Authorization"] = f"Bearer {self.token}"
        sent |= headers or {}
        body: Any = None
        if method == "POST":
            content = rpc("tools/list") if content is None else content
            is_raw = isinstance(content, bytes | Iterator)
            body = content if is_raw else json.dumps(content).encode()
        response = self.world.client.request(
            method,
            path,
            content=body,
            headers={name: value for name, value in sent.items() if value is not None},
        )
        if path == "/mcp":
            check_answer(response, self.world.forbidden)
        return response

    def ask(self, message: dict[str, Any], **headers: str | None) -> dict[str, Any]:
        """Send a JSON-RPC request that the gate must let through."""
        response = self.send(message, headers=headers)
        assert response.headers["content-type"].split(";")[0] == "application/json"
        found: dict[str, Any] = response.json()
        assert found["id"] == message["id"], found
        return found

    def call(self, tool: str, **arguments: object) -> Result:
        """Call a tool."""
        found = self.ask(calling(tool, **arguments))
        assert "result" in found, found
        return read_result(found["result"])

    def start(self, name: str, request_id: str | None = None) -> Result:
        """Start a case, by default with a request ID of its own."""
        request_id = request_id or uuid.uuid4().hex
        return self.call("start_investigation", case_id=f"case-{name}", request_id=request_id)

    def harmless(self, tool: str) -> Result:
        """Call a tool in a way that changes nothing."""
        return self.call(tool, **TOOLS[tool][1])


# Consoles


class World:
    """One data folder with accounts, and a console with the MCP server."""

    def __init__(
        self,
        folder: Path,
        cases: Sequence[str] = (),
        *,
        live: bool = False,
        **changes: Any,  # noqa: ANN401 - settings
    ) -> None:
        self.folder = folder
        self.names = tuple(cases)
        self.settings = Settings(
            RECON_DATA_DIR=folder / "data",
            **{**SECRETS, "limits": {"provider_failures": 1000}, **changes},
        )
        self.engine = store.make_engine(self.settings.app_db_path)
        store.init_db(self.engine)
        self.people: dict[str, str] = {}
        with store.write_session(self.engine) as session:
            for name, role in PEOPLE.items():
                user = identity.create_user(
                    session,
                    username=name,
                    password=PASSWORD,
                    role=role,
                    actor="cli:local",
                    params=CHEAP,
                )
                self.people[name] = f"user:{user.id}"
        self.forbidden = [
            *SECRETS.values(),
            MARKER,
            PASSWORD,
            "scrypt$",
            *spellings(folder),
            *spellings(Path.home()),
            *spellings(Path(store.__file__).parent),
        ]
        self.shared: Any = None
        self._numbers = itertools.count()
        self._server: uvicorn.Server | None = None
        self._thread: threading.Thread | None = None
        if live:
            self._listen()
        else:
            self.port = PORT
            self.app = self._make_app()
            # Answers of status 500 are looked at like all others.
            self.client: httpx2.Client = TestClient(
                self.app, base_url=self.origin, raise_server_exceptions=False
            )
            self.client.__enter__()

    @property
    def origin(self) -> str:
        """Where the console is."""
        return f"http://127.0.0.1:{self.port}"

    def _make_app(self) -> Any:  # noqa: ANN401
        """The console with the MCP server; also keeps the `Shared` that it was given."""
        from recon.console.app import create_app
        from recon.interfaces import mcp

        def mount(app: Any, shared: Any) -> Any:  # noqa: ANN401
            self.shared = shared
            return mcp.mount(app, shared)

        return create_app(
            self.settings,
            supervisor=SimpleNamespace(running=lambda: None),  # type: ignore[arg-type]
            cases=[make_case(name) for name in self.names],
            interfaces=[SimpleNamespace(mount=mount)],
            port=self.port,
        )

    def _listen(self) -> None:
        """Serve the console on a free port, in a thread."""
        listener = socket.create_server(("127.0.0.1", 0))
        self.port = listener.getsockname()[1]
        try:
            self.app = self._make_app()
        except BaseException:
            listener.close()
            raise
        config = uvicorn.Config(
            self.app, lifespan="on", log_config=None, timeout_graceful_shutdown=2
        )
        self._server = uvicorn.Server(config)
        self._thread = threading.Thread(
            target=self._server.run, kwargs={"sockets": [listener]}, daemon=True
        )
        self._thread.start()
        server = self._server
        wait_until(lambda: server.started, "the server", 20)
        self.client = httpx2.Client(
            base_url=self.origin,
            timeout=REQUEST_SECONDS,
            trust_env=False,
            # The server drops an idle connection after 5 seconds, like the client by default.
            # A request that goes out just then fails, so this client lets go first.
            limits=httpx2.Limits(keepalive_expiry=2),
        )

    def start_worker(self) -> None:
        """Start a real worker, whose providers are fake."""
        from recon.supervisor import Supervisor

        command = [sys.executable, str(WORKER), str(self.folder), *self.names]
        Supervisor(self.settings, command=command).start()

    def close(self) -> None:
        """End the console, and a worker that is left."""
        if self._server is None:
            self.client.__exit__(None, None, None)
        else:
            self.client.close()
            self._server.should_exit = True
            assert self._thread is not None
            self._thread.join(20)
        end_worker(self.settings)
        self.engine.dispose()

    # Clients and people

    def agent(
        self,
        *,
        scopes: Collection[str] = SCOPES,
        owner: str = "owner",
        interface: str = "mcp",
    ) -> Agent:
        """A new client with a token."""
        with store.write_session(self.engine) as session:
            client = clients.create_client(
                session,
                name=f"client-{next(self._numbers)}",
                owner_id=self.people[owner].removeprefix("user:"),
                actor="cli:local",
            )
        return self.token(client.id, scopes=scopes, interface=interface)

    def token(
        self, client_id: str, *, scopes: Collection[str] = SCOPES, interface: str = "mcp"
    ) -> Agent:
        """Another token of a client."""
        with store.write_session(self.engine) as session:
            token = clients.issue_token(
                session,
                client_id=client_id,
                interface=interface,
                scopes=scopes,
                actor="cli:local",
            ).token
        self.forbidden.append(token)
        return Agent(self, client_id, token)

    def revoke(self, client_id: str) -> None:
        """End every token of a client."""
        with store.write_session(self.engine) as session:
            clients.revoke_tokens(session, client_id=client_id, actor="cli:local")

    def change_role(self, person: str, role: str) -> None:
        """Give someone another role."""
        with store.write_session(self.engine) as session:
            user_id = self.people[person].removeprefix("user:")
            identity.change_role(session, user_id=user_id, role=role, actor="cli:local")

    def disable(self, person: str) -> None:
        """Disable an account."""
        with store.write_session(self.engine) as session:
            user_id = self.people[person].removeprefix("user:")
            identity.disable_user(session, user_id=user_id, actor="cli:local")

    def sign_in(self, person: str) -> str:
        """The token of a new session of someone."""
        with store.write_session(self.engine) as session:
            found = identity.sign_in(session, username=person, password=PASSWORD, params=CHEAP)
        assert isinstance(found, identity.SignedIn)
        self.forbidden.append(found.token)
        return found.token

    def decide(self, person: str, handle: str, kind: str = "approve") -> tuple[int, str | None]:
        """Decide in the console what waits about an investigation; gives status and code."""
        item = self.rows(store.review_items, run_id=handle)[-1]["id"]
        headers = {"Origin": self.origin, "Cookie": f"{COOKIE}={self.sign_in(person)}"}
        response = self.client.post(
            f"/api/reviews/{item}/decision", json={"kind": kind}, headers=headers
        )
        body = response.json()
        return response.status_code, body.get("error", {}).get("code")

    # The databases, behind the server's back

    def rows(self, table: sa.Table, **where: object) -> list[dict[str, Any]]:
        """The rows of a table, in the order they were written."""
        query = sa.select(table).order_by(sa.text("rowid"))
        for column, value in where.items():
            query = query.where(table.c[column] == value)
        with store.read_session(self.engine) as session:
            return [dict(row) for row in session.execute(query).mappings()]

    def write(self, *statements: sa.Executable) -> None:
        """Change the database."""
        with store.write_session(self.engine) as session:
            for statement in statements:
                session.execute(statement)

    def state(self, handle: str) -> CaseState:
        """The state of an investigation."""
        (row,) = self.rows(store.cases, run_id=handle)
        found: CaseState = row["state"]
        return found

    def wait(self, handle: str, state: CaseState) -> None:
        """Wait until the worker has brought an investigation to a state."""
        wait_until(lambda: self.state(handle) == state, f"the state {state}")

    def review(self, handle: str, reasons: tuple[Reason, ...] = (), error: str = "") -> None:
        """Bring a queued investigation to review without a worker."""
        (row,) = self.rows(store.cases, run_id=handle)
        case = {"run_id": handle, "case_id": row["case_id"]}
        name = row["case_id"].removeprefix("case-")
        facts = compute_facts(make_case(name))
        with store.write_session(self.engine) as session:
            store.start_investigating(session, **case, actor="system:worker")
            store.save_findings(session, **case, facts=facts, reasons=reasons)
            store.send_to_review(
                session,
                **case,
                cause="approval",
                reasons=reasons,
                proposed_candidate_id=str(candidate(name)["id"]),
                actor="system:worker",
            )
            if error:
                session.execute(
                    sa.update(store.cases).where(store.cases.c.run_id == handle).values(error=error)
                )

    def run(self, *names: str) -> str:
        """A run that a person starts, of any cases, also ones that nobody serves."""
        run_id = f"run-{uuid.uuid4().hex}"
        snapshot = self.settings.snapshot()
        with store.write_session(self.engine) as session:
            store.create_run(
                session,
                run_id=run_id,
                kind="full",
                started_by=self.people["operator"],
                snapshot=choose_system2(snapshot, snapshot.system2.model),
                case_ids=[f"case-{name}" for name in names],
                on_unavailable="refuse",
            )
        return run_id

    def add_attempt(self, handle: str, client_id: str | None, **values: object) -> None:
        """Save an attempt at a call; by default a live one of now, whose cost is unknown."""
        (row,) = self.rows(store.cases, run_id=handle)
        count = len(self.rows(store.attempts))
        attempt = {
            "id": f"attempt-{count}",
            "workflow_id": f"case:{handle}:{row['case_id']}",
            "purpose": "system2",
            "turn": 0,
            "revision": 0,
            "output_try": 0,
            "request_hash": f"hash-{count}",
            "attempt_number": 1,
            "run_id": handle,
            "case_id": row["case_id"],
            "client_id": client_id,
            "process_id": 1234,
            "mode": "live",
            "status": "started",
            "provider": "openrouter",
            "model": self.settings.system2.model,
            "reserve_nusd": 1_000_000,
            "started_at": time.time_ns() // 1_000_000,
        }
        self.write(sa.insert(store.attempts).values(attempt | values))

    def spans(self) -> list[Span]:
        """Every span that this data folder has, in the order they ended."""
        engine = open_store(self.settings.telemetry_db_path)
        try:
            with store.read_session(engine) as session:
                bodies = session.scalars(sa.select(span_table.c.body).order_by(span_table.c.id))
                return [
                    ExportTraceServiceRequest.FromString(body)
                    .resource_spans[0]
                    .scope_spans[0]
                    .spans[0]
                    for body in bodies
                ]
        finally:
            engine.dispose()


def end_worker(settings: Settings) -> None:
    """End the worker of a data folder of the tests, if one is left."""
    process_id = running_worker(settings)
    if process_id is not None:
        with contextlib.suppress(OSError):
            os.kill(process_id, getattr(signal, "SIGKILL", signal.SIGTERM))
        wait_until(lambda: running_worker(settings) is None, "the end of a worker")
