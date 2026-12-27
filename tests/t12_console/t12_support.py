"""A console on a data folder of its own, the people who use it, and what every answer must be."""

import contextlib
import json
import os
import signal
import subprocess
import sys
import time
import uuid
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx2
import sqlalchemy as sa
from starlette.testclient import TestClient
from t12_cases import candidate_id, make_case
from t12_worker import PROCESS_LOG

from recon import clients, identity, store
from recon.config import Settings
from recon.domain import CorrectionType, Reason
from recon.facts import compute_facts
from recon.models import choose_system2
from recon.worker import running_worker

WORKER = Path(__file__).with_name("t12_worker.py")
DEADLINE = 60  # seconds; reached only by a failure
PORT = 8000
HOST = f"127.0.0.1:{PORT}"
ORIGIN = f"http://{HOST}"
COOKIE = "recon_session"
ACTION = {"X-Recon-Action": "1"}
PASSWORD = "PASSWORD-of-everyone"
SECRETS = {
    "typesafe_api_key": "ts-SECRET-1111",
    "openrouter_api_key": "sk-or-SECRET-2222",
    "langfuse_public_key": "pk-SECRET-3333",
    "langfuse_secret_key": "sk-SECRET-4444",
}
CHEAP = identity.ScryptParams(2, 1, 1)
PEOPLE = {
    "viewer": "viewer",
    "operator": "operator",
    "owner": "operator",
    "approver": "approver",
    "senior": "senior_approver",
    "admin": "admin",
}
ROLES = {role: name for name, role in reversed(PEOPLE.items())}

CSP = {
    "default-src": ["'none'"],
    "script-src": ["'self'"],
    "style-src": ["'self'"],
    "img-src": ["'self'"],
    "font-src": ["'self'"],
    "connect-src": ["'self'"],
    "base-uri": ["'none'"],
    "form-action": ["'self'"],
    "frame-ancestors": ["'none'"],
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


# Answers


@dataclass(frozen=True)
class Answer:
    """An answer of the console that has passed the rules for all of them."""

    response: httpx2.Response

    @property
    def status(self) -> int:
        """The status code."""
        return self.response.status_code

    @property
    def body(self) -> Any:  # noqa: ANN401 - JSON
        """The JSON of the answer."""
        return self.response.json()

    @property
    def code(self) -> str | None:
        """The error's code, or `None` if it is a success."""
        return None if self.status == 200 else self.body["error"]["code"]

    @property
    def outcome(self) -> tuple[int, str | None]:
        """Status and code together."""
        return self.status, self.code


def check_answer(path: str, response: httpx2.Response, forbidden: Iterable[str]) -> Answer:
    """What holds for every answer, whatever was asked."""
    found = response.headers
    policy = {
        words[0]: words[1:]
        for part in found["content-security-policy"].split(";")
        if (words := part.split())
    }
    assert policy == CSP
    assert found["x-content-type-options"] == "nosniff"
    assert found["x-frame-options"] == "DENY"
    assert found["referrer-policy"] == "no-referrer"
    assert not [name for name in found if name.startswith("access-control-")]
    below_api = path.split("?")[0].startswith("/api")
    if below_api or path == "/" or path.startswith("/static"):
        assert found["cache-control"] == ("no-store" if below_api else "no-cache")
    text = response.text
    for secret in forbidden:
        assert secret not in text, f"{path} gives away {secret!r}"
    assert "Traceback" not in text
    if below_api:
        assert found["content-type"].split(";")[0] == "application/json"
        body = response.json()
        assert isinstance(body, dict)
        if response.status_code == 200:
            assert "error" not in body
        else:
            assert set(body) == {"error"}
            state = {"state"} if body["error"]["code"] == "conflict" else set()
            assert set(body["error"]) == {"code", "message"} | state
            assert body["error"]["message"].strip()
    return Answer(response)


# Consoles


@dataclass
class StubSupervisor:
    """Stands in for the supervisor where no process is needed, and keeps what it was asked."""

    process_id: int | None = None
    asked: list[str] = field(default_factory=list)
    error: Exception | None = None

    def running(self) -> int | None:
        """The process ID that a test has set."""
        return self.process_id

    def start(self) -> SimpleNamespace:
        """Pretend to start a worker."""
        self.asked.append("start")
        if self.error is not None:
            raise self.error
        new = self.process_id is None
        self.process_id = self.process_id or 4711
        return SimpleNamespace(process_id=self.process_id, new=new)

    def kill(self) -> int:
        """Pretend to kill it."""
        from recon.supervisor import NoWorker

        self.asked.append("kill")
        if self.process_id is None:
            raise NoWorker
        ended, self.process_id = self.process_id, None
        return ended


class Person:
    """Someone with a browser: sends the cookie, and an Origin with every write."""

    def __init__(self, world: "World", token: str | None = None) -> None:
        self.world = world
        self.token = token

    def request(
        self,
        method: str,
        path: str,
        json: object = None,
        headers: dict[str, str | None] | None = None,
        content: bytes | Iterable[bytes] | None = None,
    ) -> Answer:
        """Send a request. A header that is `None` is left out; without a body, it is `{}`."""
        sent: dict[str, str | None] = {"Host": HOST}
        if method != "GET":
            sent["Origin"] = ORIGIN
            sent["Content-Type"] = "application/json"
            if content is None:
                content = _json({} if json is None else json)
        if self.token is not None:
            sent["Cookie"] = f"{COOKIE}={self.token}"
        sent |= headers or {}
        response = self.world.client.request(
            method,
            path,
            content=content,
            headers={name: value for name, value in sent.items() if value is not None},
        )
        self.world.client.cookies.clear()  # each person sends their own
        return check_answer(path, response, self.world.forbidden)

    def get(self, path: str, **headers: str | None) -> Answer:
        """Read something."""
        return self.request("GET", path, headers=headers)

    def post(self, path: str, json: object = None) -> Answer:
        """Change something."""
        return self.request("POST", path, json)

    def read(self, path: str) -> Any:  # noqa: ANN401 - JSON
        """Read something that must be there."""
        answer = self.get(path)
        assert answer.status == 200, answer.response.text
        return answer.body

    def do(self, path: str, json: object = None) -> Any:  # noqa: ANN401 - JSON
        """Change something that must work."""
        answer = self.post(path, json)
        assert answer.status == 200, answer.response.text
        return answer.body

    def case(self, run_id: str, name: str) -> dict[str, Any]:
        """Everything about a case."""
        found: dict[str, Any] = self.read(f"/api/runs/{run_id}/cases/case-{name}")
        return found

    def rows(self, run_id: str) -> dict[str, dict[str, Any]]:
        """The rows of a run's cases, by name."""
        found = self.read(f"/api/cases?run={run_id}")["cases"]
        return {row["case_id"].removeprefix("case-"): row for row in found}

    def decide(self, run_id: str, name: str, kind: str, candidate: str | None = None) -> Answer:
        """Decide what waits about a case."""
        item = self.rows(run_id)[name]["review_item_id"]
        body = {"kind": kind, "candidate_id": candidate}
        return self.post(f"/api/reviews/{item}/decision", body)


def _json(value: object) -> bytes:
    return json.dumps(value).encode()


class World:
    """One data folder with accounts and a console."""

    def __init__(
        self,
        folder: Path,
        cases: Sequence[str] = (),
        *,
        real_workers: bool = False,
        interfaces: Sequence[Any] = (),
        saved: Sequence[str] | None = None,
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
            PASSWORD,
            "scrypt$",
            "RAW-REASONING",
            *spellings(folder),
            *spellings(Path.home()),
            *spellings(Path(store.__file__).parent),
        ]
        self.stub = StubSupervisor()
        self.supervisor: Any = self.new_supervisor() if real_workers else self.stub
        self.interfaces = interfaces
        self.saved = None if saved is None else [f"case-{name}" for name in saved]
        self._open()

    def _open(self) -> None:
        from recon.console.app import create_app

        self.app = create_app(
            self.settings,
            supervisor=self.supervisor,
            cases=[make_case(name) for name in self.names],
            interfaces=self.interfaces,
            port=PORT,
            saved_cases=self.saved,
        )
        # Answers of status 500 are looked at like all others.
        self.client = TestClient(self.app, base_url=ORIGIN, raise_server_exceptions=False)
        self.client.__enter__()

    def reopen(self) -> None:
        """End the console and start another one on the same data folder."""
        self.client.__exit__(None, None, None)
        if not isinstance(self.supervisor, StubSupervisor):
            self.supervisor = self.new_supervisor()
        self._open()

    def new_supervisor(self) -> Any:  # noqa: ANN401 - not written yet
        """A supervisor whose workers have fake providers."""
        from recon.supervisor import Supervisor

        command = [sys.executable, str(WORKER), str(self.folder), *self.names]
        return Supervisor(self.settings, command=command)

    def close(self) -> None:
        """End the console, and a worker that is left."""
        self.client.__exit__(None, None, None)
        end_worker(self.settings)
        self.engine.dispose()

    # People

    def sign_in(self, name: str, password: str = PASSWORD) -> Person:
        """Sign someone in through the console."""
        answer = Person(self).post("/api/sign-in", {"username": name, "password": password})
        assert answer.status == 200, answer.response.text
        token = answer.response.cookies[COOKIE]
        assert token
        self.forbidden.append(token)
        return Person(self, token)

    def make_token(self, interface: str) -> str:
        """A token of a client that `owner` has, with every scope."""
        with store.write_session(self.engine) as session:
            client = clients.create_client(
                session,
                name=f"{interface}-client",
                owner_id=self.people["owner"].removeprefix("user:"),
                actor=self.people["admin"],
            )
            token = clients.issue_token(
                session,
                client_id=client.id,
                interface=interface,
                scopes=["cases:read", "investigations:read", "investigations:create"],
                actor=self.people["admin"],
            ).token
        self.forbidden.append(token)
        return token

    # The databases, behind the console's back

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

    def in_review(
        self,
        *names: str,
        started_by: str | None = None,
        client_id: str | None = None,
        reasons: tuple[Reason, ...] = (),
        proposed: CorrectionType | None = "refund_too_low",
        cause: str = "approval",
    ) -> str:
        """Bring cases to review without a worker, in a run of their own; gives its ID."""
        run_id = f"run-{uuid.uuid4().hex}"
        snapshot = self.settings.snapshot()
        with store.write_session(self.engine) as session:
            store.create_run(
                session,
                run_id=run_id,
                kind="outside" if client_id else "full",
                started_by=started_by or self.people["operator"],
                client_id=client_id,
                snapshot=choose_system2(snapshot, snapshot.system2.model),
                case_ids=[f"case-{name}" for name in names],
                on_unavailable="refuse",
            )
            for name in names:
                case = {"run_id": run_id, "case_id": f"case-{name}"}
                facts = compute_facts(make_case(name))
                store.start_investigating(session, **case, actor="system:worker")
                store.save_findings(session, **case, facts=facts, reasons=reasons)
                store.send_to_review(
                    session,
                    **case,
                    cause=cause,
                    reasons=reasons,
                    proposed_candidate_id=proposed and candidate_id(name, proposed),
                    actor="system:worker",
                )
        return run_id

    def add_attempt(self, run_id: str, name: str, **values: object) -> str:
        """Save an attempt at a call; by default a lost one of System 2."""
        count = len(self.rows(store.attempts))
        row = {
            "id": f"attempt-{count}",
            "workflow_id": f"case:{run_id}:case-{name}",
            "purpose": "system2",
            "turn": 0,
            "revision": 0,
            "output_try": 0,
            "request_hash": f"hash-{count}",
            "attempt_number": 1,
            "run_id": run_id,
            "case_id": f"case-{name}",
            "process_id": 1234,
            "mode": "live",
            "status": "started",
            "provider": "openrouter",
            "model": self.settings.system2.model,
            "reserve_nusd": 1_000_000,
            "started_at": 1_798_000_000_000 + count,
        }
        self.write(sa.insert(store.attempts).values(row | values))
        return str((row | values)["id"])

    def processes(self) -> dict[str, list[int]]:
        """The process IDs of the workers that were started, and of those that gave up."""
        found: dict[str, list[int]] = {"started": [], "refused": []}
        for path in sorted((self.folder / PROCESS_LOG).glob("*")):
            for event in path.read_text(encoding="utf-8").split():
                found[event].append(int(path.name.split("-")[1]))
        return found


# Processes


def end_worker(settings: Settings) -> None:
    """End the worker of a data folder of the tests, if one is left."""
    process_id = running_worker(settings)
    if process_id is not None:
        with contextlib.suppress(OSError):
            os.kill(process_id, getattr(signal, "SIGKILL", signal.SIGTERM))
        wait_until(lambda: running_worker(settings) is None, "the end of a worker")


class Bystander:
    """A process that no console may touch."""

    def __init__(self) -> None:
        # `-S` and the base interpreter: on Windows, that of a virtual environment is a launcher.
        program = getattr(sys, "_base_executable", sys.executable)
        self.process = subprocess.Popen(
            [program, "-S", "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE
        )
        self.process_id = self.process.pid

    def lives(self) -> bool:
        """Whether it still runs."""
        return self.process.poll() is None

    def __enter__(self) -> "Bystander":
        return self

    def __exit__(self, *_error: object) -> None:
        self.process.communicate()
