"""T13's console with the A2A server beside the MCP server, and what every answer must be."""

import json
import sys
import time
import uuid
from collections.abc import Callable, Collection, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from typing import Any

import anyio
import httpx2
import sqlalchemy as sa
import t13_support
from a2a.types import a2a_pb2
from google.protobuf.json_format import MessageToDict, ParseDict
from t13_cases import candidate
from t13_support import SCOPES, check_text, rpc, wait_until
from t14_cases import EXPLANATION, PERSON, make_case

from recon import store
from recon.domain import CaseState, CheckResult, Proposal, Reason
from recon.facts import compute_facts
from recon.supervisor import Supervisor

WORKER = Path(__file__).with_name("t14_worker.py")
PATH = "/a2a"
CARD = "/.well-known/agent-card.json"
HEADERS = {"Content-Type": "application/json", "A2A-Version": "1.0"}
NOWHERE = "f" * 64  # a task that does not exist

# Codes of the protocol (a2a/utils/errors.py, `JSON_RPC_ERROR_CODE_MAP`).
NOT_FOUND = -32001
NOT_CANCELABLE = -32002
NO_PUSH = -32003
UNSUPPORTED = -32004
WRONG_VERSION = -32009
REFUSED = -32600
NO_METHOD = -32601
INVALID = -32602
INTERNAL = -32603

INVESTIGATION = {
    "handle",
    "case_id",
    "refused",
    "state",
    "candidate",
    "reasons",
    "check",
    "cost_nusd",
    "unknown_costs",
    "summary",
}
CHANGES = (
    store.runs,
    store.cases,
    store.client_requests,
    store.decisions,
    store.ledger,
    store.books,
    store.crash_points,
    store.review_items,
    store.audit,
)


def message(
    name: str | None = None,
    key: str | None = None,
    *,
    parts: object = None,
    at_once: bool = True,
    **more: object,
) -> dict[str, Any]:
    """The parameters that send a message, by default about a case and without waiting."""
    if parts is None:
        parts = [{"data": {"case_id": f"case-{name}"}}]
    sent = {"messageId": key or uuid.uuid4().hex, "role": "ROLE_USER", "parts": parts}
    return {"message": sent | more, "configuration": {"returnImmediately": at_once}}


# Answers


@dataclass(frozen=True)
class Task:
    """A task as a client sees it, after everything that holds for all of them was checked."""

    id: str
    context_id: str
    state: str  # without the prefix TASK_STATE_
    text: str
    data: dict[str, Any] | None  # the investigation in the status
    artifacts: list[dict[str, Any]]
    timestamp: str

    @property
    def result(self) -> dict[str, Any]:
        """The investigation of a completed task, from its only artifact."""
        (artifact,) = self.artifacts
        (part,) = artifact["parts"]
        assert set(part) <= {"data", "mediaType"}
        found: dict[str, Any] = part["data"]
        return found


def read_status(status: dict[str, Any], task_id: str, context_id: str) -> tuple[str, str, Any]:
    """State, sentence and data of a status."""
    assert set(status) == {"state", "message", "timestamp"}, status
    said = status["message"]
    assert set(said) <= {"messageId", "contextId", "taskId", "role", "parts"}
    assert said["role"] == "ROLE_AGENT"
    assert said["messageId"]
    assert (said["taskId"], said["contextId"]) == (task_id, context_id)
    text, *data = said["parts"]
    assert set(text) <= {"text", "mediaType"}
    assert text["text"].strip()
    if not data:
        return status["state"].removeprefix("TASK_STATE_"), text["text"], None
    (part,) = data
    assert set(part) <= {"data", "mediaType"}
    found = part["data"]
    assert set(found) == INVESTIGATION
    assert found["handle"] == task_id
    assert found["summary"] == text["text"]
    return status["state"].removeprefix("TASK_STATE_"), text["text"], found


def read_task(found: dict[str, Any]) -> Task:
    """A task, which must be one of the protocol and have nothing that it need not have."""
    ParseDict(found, a2a_pb2.Task())  # refuses unknown fields and wrong types
    assert set(found) <= {"id", "contextId", "status", "artifacts"}, "no history, no metadata"
    task_id, context_id = found["id"], found["contextId"]
    assert task_id
    assert context_id
    state, text, data = read_status(found["status"], task_id, context_id)
    return Task(
        id=task_id,
        context_id=context_id,
        state=state,
        text=text,
        data=data,
        artifacts=found.get("artifacts", []),
        timestamp=found["status"]["timestamp"],
    )


@dataclass(frozen=True)
class Problem:
    """An error of the protocol."""

    number: int
    message: str
    metadata: dict[str, Any]  # `data` of the exception that the official client raises

    @property
    def code(self) -> str | None:
        """Our own code, for the errors that have one."""
        return self.metadata.get("code")


def read_problem(body: dict[str, Any]) -> Problem:
    """The error in an answer."""
    assert set(body) == {"jsonrpc", "id", "error"}, body
    error = body["error"]
    assert error["message"].strip()
    infos = [one for one in error.get("data") or [] if one["@type"].endswith("ErrorInfo")]
    return Problem(error["code"], error["message"], infos[0].get("metadata", {}) if infos else {})


def check_answer(response: httpx2.Response, forbidden: Sequence[str]) -> None:
    """What holds for every answer that is not a stream."""
    if response.status_code not in (400, 403):  # those of the console, before our gate
        assert "content-length" not in response.headers, "F-21"
    assert "set-cookie" not in response.headers
    check_text(response.text, forbidden)


class Stream:
    """An open stream, read by the test itself as slowly as it likes."""

    def __init__(self, response: httpx2.Response, world: "World") -> None:
        self._lines = response.iter_lines()
        self._world = world

    def next(self) -> dict[str, Any] | None:
        """The next event as `{kind: value}`, `{"error": Problem}`, or `None` at the end."""
        for line in self._lines:
            check_text(line, self._world.forbidden)
            if not line.startswith("data:"):
                continue  # the name of an event, a comment that keeps the connection, or nothing
            body = json.loads(line.removeprefix("data:"))
            if "error" in body:
                return {"error": read_problem(body)}
            found = body["result"]
            ParseDict(found, a2a_pb2.StreamResponse())
            assert len(found) == 1
            return dict(found)
        return None

    def task(self) -> Task:
        """The next event, which must be the whole task."""
        found = self.next()
        assert found is not None, "the stream has ended"
        assert set(found) == {"task"}, found
        return read_task(found["task"])

    def update(self) -> tuple[str, dict[str, Any]]:
        """The next event, which must be a new status; gives the state and the investigation."""
        found = self.next()
        assert found is not None, "the stream has ended"
        assert set(found) == {"statusUpdate"}, found
        event = found["statusUpdate"]
        assert set(event) == {"taskId", "contextId", "status"}
        state, _, data = read_status(event["status"], event["taskId"], event["contextId"])
        assert data is not None
        return state, data


# Clients


@dataclass(frozen=True)
class Agent:
    """An outside program with its A2A token."""

    world: "World"
    client_id: str
    token: str | None

    def headers(self, changes: dict[str, str | None] | None = None) -> dict[str, str]:
        """The headers of a request. One that is `None` is left out."""
        sent: dict[str, str | None] = dict(HEADERS)
        if self.token is not None:
            sent["Authorization"] = f"Bearer {self.token}"
        sent |= changes or {}
        return {name: value for name, value in sent.items() if value is not None}

    def send(
        self,
        content: object = None,
        *,
        method: str = "POST",
        path: str = PATH,
        headers: dict[str, str | None] | None = None,
    ) -> httpx2.Response:
        """Send one HTTP request, by default one that only reads."""
        body: Any = None
        if method == "POST":
            content = rpc("ListTasks", {}) if content is None else content
            is_raw = isinstance(content, bytes | Iterator)
            body = content if is_raw else json.dumps(content).encode()
        response = self.world.client.request(
            method, path, content=body, headers=self.headers(headers)
        )
        if path == PATH:
            check_answer(response, self.world.forbidden)
        return response

    def body(self, method: str, params: object, **headers: str | None) -> dict[str, Any]:
        """The answer to a JSON-RPC request that the gate lets through."""
        response = self.send(rpc(method, params), headers=headers)
        assert response.status_code == 200, response.text
        assert response.headers["content-type"].split(";")[0] == "application/json"
        found: dict[str, Any] = response.json()
        assert (found["jsonrpc"], found["id"]) == ("2.0", 1)
        return found

    def ask(self, method: str, params: object, **headers: str | None) -> dict[str, Any]:
        """The result of a request that must work."""
        found = self.body(method, params, **headers)
        assert "result" in found, found
        result: dict[str, Any] = found["result"]
        return result

    def fail(self, method: str, params: object, **headers: str | None) -> Problem:
        """The error of a request that must not work."""
        return read_problem(self.body(method, params, **headers))

    def start(self, name: str | None = None, key: str | None = None, **options: Any) -> Task:  # noqa: ANN401
        """Send a message that must give a task."""
        found = self.ask("SendMessage", message(name, key, **options))
        assert set(found) == {"task"}
        return read_task(found["task"])

    def get(self, task_id: str) -> Task:
        """A task as it is now."""
        return read_task(self.ask("GetTask", {"id": task_id}))

    @contextmanager
    def stream(self, method: str, params: object) -> Iterator[Stream]:
        """Open a stream; leaving the block ends the connection."""
        with self.world.client.stream(
            "POST", PATH, json=rpc(method, params), headers=self.headers()
        ) as response:
            assert response.status_code == 200
            assert "content-length" not in response.headers, "F-21"
            if response.headers["content-type"].split(";")[0] != "text/event-stream":
                response.read()
                check_answer(response, self.world.forbidden)
                raise StreamRefused(read_problem(response.json()))
            yield Stream(response, self.world)

    def follow(self, task: Task) -> Any:  # noqa: ANN401 - a context manager
        """Subscribe to a task."""
        return self.stream("SubscribeToTask", {"id": task.id})


class StreamRefused(Exception):
    """The answer was an error and no stream."""

    def __init__(self, problem: Problem) -> None:
        super().__init__(str(problem))
        self.problem = problem


def without_a_server(
    agent: Agent,
    request: dict[str, Any],
    *,
    sent: Callable[[str], None] = lambda _text: None,
    gone: Event | None = None,
) -> Any:  # noqa: ANN401 - a `Future` that gives all the text
    """Make a request straight to the console, where a test can step in between two events.

    `sent` gets each piece of the answer before the console can go on. The client has gone once
    `gone` is set.
    """
    body = json.dumps(request).encode()
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "scheme": "http",
        "method": "POST",
        "path": PATH,
        "raw_path": PATH.encode(),
        "root_path": "",
        "query_string": b"",
        "headers": [
            (name.lower().encode(), value.encode())
            for name, value in {**agent.headers(), "Host": agent.world.origin[7:]}.items()
        ],
        "client": ("127.0.0.1", 50_000),
        "server": ("127.0.0.1", agent.world.port),
        "state": {},
    }
    asked = False
    pieces: list[str] = []

    async def receive() -> dict[str, Any]:
        nonlocal asked
        if not asked:
            asked = True
            return {"type": "http.request", "body": body, "more_body": False}
        while gone is None or not gone.is_set():
            await anyio.sleep(0.05)
        return {"type": "http.disconnect"}

    async def send(event: Any) -> None:  # noqa: ANN401 - as ASGI gives it
        if event["type"] == "http.response.start":
            assert event["status"] == 200
        elif text := event.get("body", b"").decode():
            check_text(text, agent.world.forbidden)
            pieces.append(text)
            sent(text)

    async def run() -> str:
        await agent.world.app(scope, receive, send)
        return "".join(pieces)

    portal: Any = agent.world.client.portal  # type: ignore[attr-defined] # of a `TestClient`
    return portal.start_task_soon(run)


# Consoles


class World(t13_support.World):
    """One data folder with accounts, and a console with both interfaces."""

    def __init__(self, folder: Path, cases: Sequence[str] = (), **options: Any) -> None:  # noqa: ANN401
        super().__init__(folder, cases, **options)
        self.forbidden += [*PERSON.split(), "PERSON_"]
        self.supervisor = Supervisor(
            self.settings, command=[sys.executable, str(WORKER), str(folder), *self.names]
        )

    def _make_app(self) -> Any:  # noqa: ANN401
        """The console with both interfaces; also keeps the `Shared` that they were given."""
        from recon.console.app import create_app
        from recon.interfaces import a2a, mcp

        def mount(app: Any, shared: Any) -> Any:  # noqa: ANN401
            self.shared = shared
            return a2a.mount(app, shared)

        return create_app(
            self.settings,
            supervisor=SimpleNamespace(running=lambda: None),  # type: ignore[arg-type]
            cases=[make_case(name) for name in self.names],
            interfaces=[mcp, SimpleNamespace(mount=mount)],
            port=self.port,
        )

    def start_worker(self) -> None:
        """Start a real worker, whose providers and detector are fake."""
        self.supervisor.start()

    def agent(
        self, *, scopes: Collection[str] = SCOPES, owner: str = "owner", interface: str = "a2a"
    ) -> Any:  # noqa: ANN401 - an `Agent`, or that of T13 for MCP
        """A new client with a token."""
        return super().agent(scopes=scopes, owner=owner, interface=interface)

    def token(
        self, client_id: str, *, scopes: Collection[str] = SCOPES, interface: str = "a2a"
    ) -> Any:  # noqa: ANN401
        """Another token of a client."""
        found = super().token(client_id, scopes=scopes, interface=interface)
        return found if interface == "mcp" else Agent(self, client_id, found.token)

    def written(self) -> list[int]:
        """How many rows there are of everything that a request could change."""
        return [len(self.rows(table)) for table in CHANGES]

    def set_state(self, handle: str, state: CaseState, **values: object) -> None:
        """Put a case in a state, whatever it was in."""
        cases = store.cases
        self.write(sa.update(cases).where(cases.c.run_id == handle).values(state=state, **values))

    def review(self, handle: str, reasons: tuple[Reason, ...] = (), error: str = "") -> None:
        """Bring a queued case to review without a worker, with a proposal full of free text."""
        (row,) = self.rows(store.cases, run_id=handle)
        case = {"run_id": handle, "case_id": row["case_id"]}
        name = row["case_id"].removeprefix("case-")
        chosen = str(candidate(name)["id"])
        with store.write_session(self.engine) as session:
            store.start_investigating(session, **case, actor="system:worker")
            store.save_findings(
                session, **case, facts=compute_facts(make_case(name)), reasons=reasons
            )
            store.save_reduction(
                session,
                **case,
                reduced_case=make_case(name).model_dump(mode="json"),
                names={"PERSON_1": PERSON},
            )
            store.send_to_review(
                session,
                **case,
                cause="approval",
                reasons=reasons,
                proposed_candidate_id=chosen,
                proposal=Proposal(candidate_id=chosen, claims=(), explanation=EXPLANATION),
                check=CheckResult(status="passed", failed_claims=(), supports_candidate=True),
                actor="system:worker",
            )
            if error:
                session.execute(
                    sa.update(store.cases).where(store.cases.c.run_id == handle).values(error=error)
                )


def as_dict(found: Any) -> dict[str, Any]:  # noqa: ANN401 - any message of the protocol
    """A message of the official client as JSON."""
    result: dict[str, Any] = MessageToDict(found)
    return result


def eventually(look: Callable[[], object], what: str) -> None:
    """Wait for something that asks the server, so not often: a client has 30 requests a minute."""

    def slow() -> object:
        found = look()
        if not found:
            time.sleep(1)
        return found

    wait_until(slow, what, 25)
