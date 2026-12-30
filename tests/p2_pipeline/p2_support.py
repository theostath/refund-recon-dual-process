"""A data folder with accounts, worker processes, a console with MCP, and a search for leaks."""

import base64
import binascii
import contextlib
import json
import os
import re
import signal
import sqlite3
import subprocess
import sys
import time
import uuid
from collections.abc import Callable, Iterator, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx2
import sqlalchemy as sa
from dbos import DBOSClient
from google.protobuf.message import DecodeError
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from p2_cases import leaks, make_case
from p2_fake import LANGFUSE, REQUESTS
from p2_worker import WorkerPlan

from recon import clients, identity, store
from recon.config import RunSnapshot, Settings
from recon.domain import case_workflow_id
from recon.models import choose_system2
from recon.service import Service

WORKER = Path(__file__).with_name("p2_worker.py")
DEADLINE = 60  # seconds; reached only by a failure
PASSWORD = "a long password"
PORT = 8765
ORIGIN = f"http://127.0.0.1:{PORT}"
COOKIE = "recon_session"
# What people read and typed is kept here, and nowhere else.
NAME_COLUMNS = frozenset({"reductions.names", "questions.question", "questions.names"})
PEOPLE = {
    "viewer": "viewer",
    "operator": "operator",
    "approver": "approver",
    "senior": "senior_approver",
    "admin": "admin",
}
AT_REST = (
    "posted",
    "already_posted",
    "closed_match",
    "closed_no_correction",
    "closed_rejected",
    "in_review",
    "cancelled",
)


def wait_until(condition: Callable[[], object], what: str) -> None:
    """Wait for a condition; running out of time is a failure."""
    deadline = time.monotonic() + DEADLINE
    while not condition():
        assert time.monotonic() < deadline, f"waited in vain for {what}"
        time.sleep(0.03)


# Looking for what must not be there

_ESCAPE = re.compile(r"\\+u([0-9a-fA-F]{4})")
_BASE64 = re.compile(r"[A-Za-z0-9+/]{16,}={0,2}")


def without_ids(body: bytes) -> bytes:
    """Spans without their random IDs and their times, whose bytes can read as a short name.

    Anything else, and all that can hold a text, stays as it is.
    """
    request = ExportTraceServiceRequest()
    try:
        request.ParseFromString(body)
    except DecodeError:
        return body
    if not request.resource_spans or request.SerializeToString() != body:
        return body
    for resource in request.resource_spans:
        for scope in resource.scope_spans:
            for span in scope.spans:
                for field in ("trace_id", "span_id", "parent_span_id"):
                    span.ClearField(field)
                span.ClearField("start_time_unix_nano")
                span.ClearField("end_time_unix_nano")
                for link in span.links:
                    link.ClearField("trace_id")
                    link.ClearField("span_id")
                for event in span.events:
                    event.ClearField("time_unix_nano")
    return request.SerializeToString()


def readable(value: object) -> str:
    """Everything that a stored value says: escapes and base64 (as in DBOS's pickles) undone."""
    if isinstance(value, bytes):
        value = without_ids(value).decode("utf-8", "ignore")
    text = str(value)
    parts = [text]
    for found in _BASE64.findall(text):
        with contextlib.suppress(binascii.Error):
            parts.append(base64.b64decode(found).decode("utf-8", "ignore"))
    return _ESCAPE.sub(lambda match: chr(int(match[1], 16)), "\n".join(parts))


def leaks_in(value: object) -> list[str]:
    """The planted words in a stored value or a message."""
    return leaks(readable(value))


def database_leaks(path: Path) -> dict[str, list[str]]:
    """The planted words in each column of a SQLite database."""
    found: dict[str, set[str]] = {}
    with contextlib.closing(sqlite3.connect(path)) as connection:
        tables = connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        for (table,) in tables.fetchall():
            rows = connection.execute(f'SELECT * FROM "{table}"')  # noqa: S608 - its own names
            columns = [column[0] for column in rows.description]
            for row in rows:
                for column, value in zip(columns, row, strict=True):
                    if isinstance(value, str | bytes) and (words := leaks_in(value)):
                        found.setdefault(f"{table}.{column}", set()).update(words)
    return {place: sorted(words) for place, words in found.items()}


class Worker:
    """A worker process, whose first line of output is its process ID.

    On Windows the Python of a virtual environment is a launcher that runs the real one as its
    child, so the ID that `Popen` gives is not the worker's.
    """

    def __init__(self, folder: Path, number: int, plan: WorkerPlan) -> None:
        self.output = folder / f"worker-{number}.log"
        # Telemetry is sent only by a process that does not look like a test.
        hidden = ("PYTEST_CURRENT_TEST", "CI")
        with self.output.open("w", encoding="utf-8") as output:
            self.process = subprocess.Popen(
                [sys.executable, str(WORKER), json.dumps(asdict(plan))],
                cwd=folder,
                env={key: value for key, value in os.environ.items() if key not in hidden}
                | {"PYTHONUTF8": "1"},
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.STDOUT,
            )

    def text(self) -> str:
        """What the process printed."""
        return self.output.read_text(encoding="utf-8", errors="replace")

    def exit_code(self) -> int:
        """Wait for the process to end by itself."""
        return self.process.wait(DEADLINE)

    def kill(self) -> None:
        """End the process at once, as a crash would; nothing in it can react."""
        if self.process.poll() is None:
            wait_until(lambda: "\n" in self.text(), "the worker's process ID")
            with contextlib.suppress(OSError):
                process_id = int(self.text().split("\n", 1)[0])
                os.kill(process_id, getattr(signal, "SIGKILL", signal.SIGTERM))
        self.process.wait(DEADLINE)


class World:
    """One data folder. The test process is the console; workers are other processes."""

    def __init__(self, folder: Path, cases: Sequence[str], *, accounts: bool = True) -> None:
        self.folder = folder
        self.names = tuple(cases)
        self.changes: dict[str, Any] = {
            "RECON_DATA_DIR": str(folder / "data"),
            "typesafe_api_key": "ts-test",
            "openrouter_api_key": "sk-or-test",
            "langfuse_public_key": "pk-test",
            "langfuse_secret_key": "sk-test",
            "langfuse_base_url": "https://langfuse.invalid",
            # One case's trouble must not pause another's, and System 2 reads all seven records.
            "limits": {"provider_failures": 1000, "tool_calls_per_case": 8},
        }
        self.settings = Settings(**self.changes)
        self.service = Service(self.settings, cases=[make_case(name) for name in cases])
        self.engine = store.make_engine(self.settings.app_db_path)
        self.workers: list[Worker] = []
        self.people: dict[str, str] = {}
        self._client: Any = None
        self._token = ""
        with store.write_session(self.engine) as session:
            for name, role in PEOPLE.items() if accounts else ():
                user = identity.create_user(
                    session,
                    username=name,
                    password=PASSWORD,
                    role=role,
                    actor="cli:local",
                    params=identity.ScryptParams(2, 1, 1),
                )
                self.people[name] = f"user:{user.id}"

    def close(self) -> None:
        """End what is left of this world."""
        if self._client is not None:
            self._client.__exit__(None, None, None)
        for worker in self.workers:
            worker.kill()
        self.service.close()
        self.engine.dispose()

    # Work

    def start_worker(self, detector: str = "real") -> Worker:
        """Start a worker with the fake providers."""
        plan = WorkerPlan(str(self.folder), self.changes, self.names, detector)  # type: ignore[arg-type]
        self.workers.append(Worker(self.folder, len(self.workers), plan))
        return self.workers[-1]

    def start(self, *names: str) -> str:
        """An operator starts a run of these cases; gives its ID."""
        started = self.service.start_run(
            actor=self.people["operator"], case_ids=[f"case-{name}" for name in names]
        )
        assert len(started.queued) == len(names), started.skipped
        return started.run_id

    def evaluate(
        self,
        name: str,
        *,
        arm: Any = "both",  # noqa: ANN401 - one of the three arms
        snapshot: RunSnapshot | None = None,
        split: str | None = "development",
    ) -> str:
        """Start one case as the evaluation does, in one of its arms; gives the run's ID."""
        chosen = snapshot or self.settings.snapshot()
        return self.service.start_evaluation(
            case_ids=[f"case-{name}"],
            snapshot=choose_system2(chosen, chosen.system2.model),
            book_id=self.service.open_book(actor=self.people["operator"]),
            arm=arm,
            split=split,
            manifest_hash="0" * 64,
        ).run_id

    def save_start(
        self, name: str, snapshot: RunSnapshot | None = None, *, split: str | None = None
    ) -> str:
        """Save a run as a program does that dies before it queues the work.

        With a split it is a run of the evaluation.
        """
        run_id = f"run-{uuid.uuid4().hex}"
        chosen = snapshot or self.settings.snapshot()
        with store.write_session(self.engine) as session:
            store.create_run(
                session,
                run_id=run_id,
                kind="full" if split is None else "evaluation",
                started_by=self.people["operator"],
                snapshot=choose_system2(chosen, chosen.system2.model),
                case_ids=[f"case-{name}"],
                on_unavailable="refuse",
            )
            session.execute(
                sa.update(store.runs).where(store.runs.c.id == run_id).values(split=split)
            )
        return run_id

    def wait(self, run_id: str, name: str) -> dict[str, Any]:
        """Wait until a case needs no more of the worker; gives its row."""

        def rests() -> bool:
            for worker in self.workers[-1:]:
                assert worker.process.poll() is None, f"the worker ended: {worker.text()[-3000:]}"
            return self.case(run_id, name)["state"] in AT_REST

        wait_until(rests, f"{name} of {run_id}\n{self.printed()}")
        return self.case(run_id, name)

    def printed(self) -> str:
        """What the workers printed."""
        return "\n".join(worker.text()[-3000:] for worker in self.workers)

    # What was saved and sent

    def rows(self, table: sa.Table | str, **where: object) -> list[dict[str, Any]]:
        """The rows of a table of the application database, in the order they were written."""
        if isinstance(table, str):  # one that only the reduction has
            table = getattr(store, table)
        query = sa.select(table).order_by(sa.text("rowid"))
        for column, value in where.items():
            query = query.where(table.c[column] == value)
        with store.read_session(self.engine) as session:
            return [dict(row) for row in session.execute(query).mappings()]

    def case(self, run_id: str, name: str) -> dict[str, Any]:
        """The row of a case."""
        (row,) = self.rows(store.cases, run_id=run_id, case_id=f"case-{name}")
        return row

    def requests(self, name: str | None = None, purpose: str | None = None) -> list[dict[str, Any]]:
        """The requests that the providers received, in order."""
        return [
            one
            for one in self._lines(REQUESTS)
            if name in (None, one["case"]) and purpose in (None, one["purpose"])
        ]

    def sent(self) -> list[bytes]:
        """What Langfuse received."""
        return [base64.b64decode(one["body"]) for one in self._lines(LANGFUSE)]

    def _lines(self, name: str) -> list[dict[str, Any]]:
        path = self.folder / name
        lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
        return [json.loads(line) for line in lines]

    def outbox(self, run_id: str) -> list[str]:
        """The state of each queued span of a run."""
        query = "SELECT state FROM outbox JOIN spans ON spans.id = outbox.span WHERE run_id = ?"
        with contextlib.closing(sqlite3.connect(self.settings.telemetry_db_path)) as connection:
            return [row[0] for row in connection.execute(query, (run_id,))]

    def question_outbox(self, question_id: str) -> list[str]:
        """The state of each queued span of a question, which has no run."""
        query = (
            "SELECT state FROM outbox JOIN spans ON spans.id = outbox.span WHERE workflow_id = ?"
        )
        with contextlib.closing(sqlite3.connect(self.settings.telemetry_db_path)) as connection:
            return [row[0] for row in connection.execute(query, (f"question:{question_id}",))]

    def workflow(self, run_id: str, name: str) -> str | None:
        """What DBOS says about a case's workflow."""
        return self.workflow_status(case_workflow_id(run_id, f"case-{name}"))

    def workflow_status(self, workflow_id: str) -> str | None:
        """The status of a workflow, or `None` if DBOS does not have it."""
        client = DBOSClient(
            system_database_url=f"sqlite:///{self.settings.dbos_db_path.as_posix()}",
            retry_connection_errors=False,
        )
        try:
            found = client.list_workflows(workflow_ids=[workflow_id])
        finally:
            client.destroy()
        return found[0].status if found else None

    def leaks(self) -> dict[str, list[str]]:
        """Every place that has a planted word and is not `NAME_COLUMNS`, where they belong."""
        found: dict[str, list[str]] = {}
        settings = self.settings
        for path in (settings.app_db_path, settings.dbos_db_path, settings.telemetry_db_path):
            for place, words in database_leaks(path).items():
                if place not in NAME_COLUMNS:
                    found[f"{path.stem}/{place}"] = words
        for number, request in enumerate(self.requests()):
            if words := leaks_in(json.dumps(request["body"])):
                found[f"request {number}, {request['purpose']}"] = words
        for number, body in enumerate(self.sent()):
            if words := leaks_in(body):
                found[f"Langfuse {number}"] = words
        for worker in self.workers:
            if words := leaks_in(worker.text()):
                found[worker.output.name] = words
        return found

    # The console and MCP

    @property
    def client(self) -> Any:  # noqa: ANN401 - Starlette's test client
        """A browser on the console of this data folder, which also serves MCP."""
        if self._client is None:
            from starlette.testclient import TestClient

            from recon.console.app import create_app
            from recon.interfaces import mcp

            app = create_app(
                self.settings,
                supervisor=SimpleNamespace(running=lambda: None),  # type: ignore[arg-type]
                cases=[make_case(name) for name in self.names],
                interfaces=[SimpleNamespace(mount=mcp.mount)],
                port=PORT,
            )
            self._client = TestClient(app, base_url=ORIGIN, raise_server_exceptions=False)
            self._client.__enter__()
        return self._client

    def get(self, path: str, person: str | None = "approver") -> httpx2.Response:
        """Read something of the console, signed in as this person."""
        headers = {}
        if person is not None:
            answer = self.client.post(
                "/api/sign-in",
                json={"username": person, "password": PASSWORD},
                headers={"Origin": ORIGIN},
            )
            assert answer.status_code == 200, answer.text
            headers["Cookie"] = f"{COOKIE}={answer.cookies[COOKIE]}"
        self.client.cookies.clear()
        return self.client.get(path, headers=headers)

    def call(self, tool: str, **arguments: object) -> httpx2.Response:
        """Call a tool of the MCP server as an outside program."""
        if not self._token:
            with store.write_session(self.engine) as session:
                client = clients.create_client(
                    session,
                    name="outside",
                    owner_id=self.people["operator"].removeprefix("user:"),
                    actor=self.people["admin"],
                )
                self._token = clients.issue_token(
                    session,
                    client_id=client.id,
                    interface="mcp",
                    scopes=["cases:read", "investigations:read", "investigations:create"],
                    actor=self.people["admin"],
                ).token
        return self.client.post(
            "/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": tool, "arguments": arguments},
            },
            headers={
                "Authorization": f"Bearer {self._token}",
                "Accept": "application/json, text/event-stream",
                "MCP-Protocol-Version": "2025-11-25",
            },
        )


def strings(value: object) -> Iterator[str]:
    """Every text in a JSON value."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from strings(item)


def old_world(folder: Path, *more: str) -> tuple[World, dict[str, str]]:
    """A data folder from before the reduction (see `p2_build_old_state`), and the run of each case.

    `more` are cases that the new worker knows too.

    The console of the new program has opened it, as a person starts that before a worker.
    """
    source = Path(__file__).with_name("old_state")
    (folder / "data").mkdir()
    for path in source.glob("*.sql"):
        with contextlib.closing(sqlite3.connect(folder / "data" / f"{path.stem}.sqlite")) as made:
            made.executescript(path.read_text(encoding="utf-8"))
    index = json.loads((source / "index.json").read_text(encoding="utf-8"))
    world = World(folder, (*index["runs"], *more), accounts=False)
    world.people = index["people"]
    return world, index["runs"]


# Commands


@dataclass(frozen=True)
class Done:
    """What a command gave."""

    code: int
    out: str
    err: str


def command(folder: Path, *arguments: str, broken_model: bool = False) -> Done:
    """Run `recon` in a process of its own with the fake providers, and the data in `folder`."""
    site = Path(__file__).with_name("p2_site")
    code = "import sys; from recon.cli import main; sys.exit(main(sys.argv[1:]))"
    environment = os.environ | {
        "PYTHONPATH": os.pathsep.join(filter(None, (str(site), os.environ.get("PYTHONPATH")))),
        "PYTHONUTF8": "1",
        "P2_FOLDER": str(folder),
        "P2_BROKEN_MODEL": "yes" if broken_model else "",
        "RECON_DATA_DIR": str(folder / "var"),
        "TYPESAFE_API_KEY": "ts-test",
        "OPENROUTER_API_KEY": "sk-or-test",
        "LIMITS__TOOL_CALLS_PER_CASE": "8",
    }
    ended = subprocess.run(
        [sys.executable, "-c", code, *arguments],
        cwd=folder,
        env=environment,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=DEADLINE,
        check=False,
    )
    return Done(ended.returncode, ended.stdout, ended.stderr)


def requests_in(folder: Path) -> list[dict[str, Any]]:
    """What the fake providers of `command` received."""
    path = folder / REQUESTS
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    return [json.loads(line) for line in lines]
