"""A data folder with accounts, a service and real worker processes."""

import json
import os
import signal
import subprocess
import sys
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import asdict
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from dbos import DBOSClient
from sqlalchemy.orm import Session
from t10_cases import candidate_id, make_case
from t10_fake import REQUEST_LOG
from t10_worker import WorkerPlan

from recon import clients, identity, store
from recon.config import RunSnapshot, Settings
from recon.domain import CorrectionType, Decision, Reason, case_workflow_id
from recon.facts import compute_facts
from recon.models import choose_system2
from recon.service import CaseView, Service
from recon.telemetry import StoredSpan, open_store, read_spans

WORKER = Path(__file__).with_name("t10_worker.py")
DEADLINE = 60  # seconds; reached only by a failure
APPROVE = Decision(kind="approve")
REJECT = Decision(kind="reject")
SETTLED = ("posted", "already_posted", "closed_match", "closed_no_correction", "closed_rejected")
AT_REST = (*SETTLED, "in_review", "cancelled")
PEOPLE = {
    "viewer": "viewer",
    "operator": "operator",
    "owner": "operator",
    "approver": "approver",
    "second-approver": "approver",
    "leaver": "approver",
    "mover": "approver",
    "senior": "senior_approver",
    "admin": "admin",
}


def wait_until(condition: Callable[[], object], what: str, seconds: float = DEADLINE) -> None:
    """Wait for a condition; running out of time is a failure."""
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, f"waited in vain for {what}"
        time.sleep(0.03)


def replace_with(name: str, kind: CorrectionType) -> Decision:
    """A decision for another candidate of a case."""
    return Decision(kind="replace", candidate_id=candidate_id(name, kind))


class Worker:
    """A worker process of a world, whose first line of output is its process ID.

    On Windows the Python of a virtual environment is a launcher that runs the real one as its
    child. So the ID that `Popen` gives is not the worker's.
    """

    def __init__(self, folder: Path, number: int, command: Sequence[str]) -> None:
        self.output = folder / f"worker-{number}.log"
        flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        with self.output.open("w", encoding="utf-8") as output:
            self.process = subprocess.Popen(
                [sys.executable, *command],
                cwd=folder,
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.STDOUT,
                creationflags=flags,
            )

    @property
    def pid(self) -> int:
        """The process ID of the worker itself."""
        wait_until(lambda: "\n" in self.text(), "the worker's process ID")
        return int(self.text().split("\n", 1)[0])

    def text(self) -> str:
        """What the process printed."""
        return self.output.read_text(encoding="utf-8", errors="replace")

    def printed(self) -> str:
        """What the process printed after its ID."""
        return self.text().partition("\n")[2].strip()

    def exit_code(self, seconds: float = DEADLINE) -> int:
        """Wait for the process to end by itself."""
        try:
            return self.process.wait(seconds)
        except subprocess.TimeoutExpired:
            raise AssertionError(f"the worker did not end: {self.text()}") from None

    def kill(self) -> None:
        """End the process at once, as a crash would; nothing in it can react."""
        if self.process.poll() is None:
            os.kill(self.pid, getattr(signal, "SIGKILL", signal.SIGTERM))
        self.process.wait()  # the launcher ends after the worker


class World:
    """One data folder. The test process is the console; workers are other processes."""

    def __init__(self, folder: Path, cases: Sequence[str], changes: dict[str, Any]) -> None:
        self.folder = folder
        self.names = tuple(cases)
        self.changes: dict[str, Any] = {
            "RECON_DATA_DIR": str(folder / "data"),
            "typesafe_api_key": "ts-test",
            "openrouter_api_key": "sk-or-test",
            # High enough that one case's trouble never pauses another's provider.
            "limits": {"provider_failures": 1000},
            **changes,
        }
        self.settings = Settings(**self.changes)
        self.service = Service(self.settings, cases=[make_case(name) for name in cases])
        self.engine = store.make_engine(self.settings.app_db_path)
        self.workers: list[Worker] = []
        self.tokens: dict[str, str] = {}
        with store.write_session(self.engine) as session:
            for name, role in PEOPLE.items():
                user = identity.create_user(
                    session,
                    username=name,
                    password="a long password",
                    role=role,
                    actor="cli:local",
                    params=identity.ScryptParams(2, 1, 1),
                )
                setattr(self, name.replace("-", "_"), f"user:{user.id}")

    viewer: str
    operator: str
    owner: str
    approver: str
    second_approver: str
    leaver: str
    mover: str
    senior: str
    admin: str

    # Processes

    def start_worker(self, **plan: Any) -> Worker:  # noqa: ANN401 - fields of `WorkerPlan`
        """Start a worker with the fake providers."""
        values = {"folder": str(self.folder), "settings": self.changes, "cases": self.names}
        return self._started([str(WORKER), json.dumps(asdict(WorkerPlan(**(values | plan))))])

    def start_command(self, *arguments: str) -> Worker:
        """Start `recon worker` itself; its settings come from the environment."""
        code = (
            "import os, sys; print(os.getpid(), flush=True); "
            "from recon.cli import main; sys.exit(main(sys.argv[1:]))"
        )
        return self._started(["-c", code, "worker", *arguments])

    def _started(self, command: Sequence[str]) -> Worker:
        self.workers.append(Worker(self.folder, len(self.workers), command))
        return self.workers[-1]

    def close(self) -> None:
        """End what is left of this world."""
        for worker in self.workers:
            worker.kill()
        self.service.close()
        self.engine.dispose()

    # Actions

    def start(self, *names: str, **choice: str) -> str:
        """An operator starts a run of these cases; gives its ID."""
        started = self.service.start_run(
            actor=self.operator, case_ids=[f"case-{name}" for name in names], **choice
        )
        assert set(started.queued) == {f"case-{name}" for name in names}, started.skipped
        return started.run_id

    def view(self, run_id: str, name: str) -> CaseView:
        """The case as it is now."""
        return self.service.get_case(actor=self.viewer, run_id=run_id, case_id=f"case-{name}")

    def wait(self, run_id: str, name: str, *states: str) -> CaseView:
        """Wait for the case to reach one of the states."""
        found = self.service.get_case(
            actor=self.viewer,
            run_id=run_id,
            case_id=f"case-{name}",
            until=states or AT_REST,
            timeout=DEADLINE,
        )
        assert found.state in (states or AT_REST), f"{name}: {found}\n{self.printed()}"
        return found

    def printed(self) -> str:
        """What the workers printed, for a failure's message."""
        return "\n".join(worker.text()[-3000:] for worker in self.workers)

    def decide(self, view: CaseView, decision: Decision = APPROVE, actor: str | None = None) -> str:
        """Decide a case's open review item; gives the item."""
        assert view.review_item_id is not None
        self.service.decide(
            actor=actor or self.approver, review_item_id=view.review_item_id, decision=decision
        )
        return view.review_item_id

    def in_review(
        self,
        *names: str,
        proposed: CorrectionType | None = "refund_too_low",
        reasons: tuple[Reason, ...] = (),
        snapshot: RunSnapshot | None = None,
    ) -> dict[str, str]:
        """Bring new cases to review without a worker; gives the item of each."""
        run_id = f"run-{uuid.uuid4().hex}"
        items = {}
        with store.write_session(self.engine) as session:
            self._save_run(session, run_id, names, snapshot)
            for name in names:
                case = {"run_id": run_id, "case_id": f"case-{name}"}
                facts = compute_facts(make_case(name))
                store.start_investigating(session, **case, actor="system:worker")
                store.save_findings(session, **case, facts=facts, reasons=reasons)
                items[name] = store.send_to_review(
                    session,
                    **case,
                    cause="approval",
                    reasons=reasons,
                    proposed_candidate_id=proposed and candidate_id(name, proposed),
                    actor="system:worker",
                )
        return items

    def save_start(self, *names: str) -> str:
        """Save a run as a console does that dies before it queues the work."""
        run_id = f"run-{uuid.uuid4().hex}"
        with store.write_session(self.engine) as session:
            self._save_run(session, run_id, names, None)
        return run_id

    def save_decision(self, item: str, decision: Decision = APPROVE) -> None:
        """Save a decision as a console does that dies before it queues the work."""
        with store.write_session(self.engine) as session:
            store.queue_decision(
                session, review_item_id=item, decision=decision, actor=self.approver
            )

    def _save_run(
        self, session: Session, run_id: str, names: Sequence[str], snapshot: RunSnapshot | None
    ) -> None:
        chosen = snapshot or self.settings.snapshot()
        store.create_run(
            session,
            run_id=run_id,
            kind="full",
            started_by=self.operator,
            snapshot=choose_system2(chosen, chosen.system2.model),
            case_ids=[f"case-{name}" for name in names],
            on_unavailable="refuse",
        )

    def make_client(self, name: str, *scopes: str) -> str:
        """A client of `owner` with a token for MCP; gives the client's ID."""
        chosen = scopes or ("investigations:create", "investigations:read")
        with store.write_session(self.engine) as session:
            client = clients.create_client(
                session, name=name, owner_id=self.owner.removeprefix("user:"), actor=self.admin
            )
            self.tokens[client.id] = clients.issue_token(
                session, client_id=client.id, interface="mcp", scopes=chosen, actor=self.admin
            ).token
        return client.id

    # What was saved

    def rows(self, table: sa.Table, **where: object) -> list[dict[str, Any]]:
        """The rows of a table, in the order they were written."""
        query = sa.select(table).order_by(sa.text("rowid"))
        for column, value in where.items():
            query = query.where(table.c[column] == value)
        with store.read_session(self.engine) as session:
            return [dict(row) for row in session.execute(query).mappings()]

    def row(self, table: sa.Table, **where: object) -> dict[str, Any]:
        """The only row that matches."""
        found = self.rows(table, **where)
        assert len(found) == 1, f"{len(found)} rows in {table.name} for {where}"
        return found[0]

    def write(self, statement: sa.Update | sa.Insert | sa.TextClause) -> None:
        """Change the database behind the program's back."""
        with store.write_session(self.engine) as session:
            session.execute(statement)

    def actions(self, target: str) -> list[tuple[str, str]]:
        """Action and actor of the audit rows of a target."""
        return [(row["action"], row["actor"]) for row in self.rows(store.audit, target=target)]

    def requests(self, name: str) -> list[str]:
        """The purposes of the requests that the providers received about a case."""
        found = [json.loads(line) for line in self.lines(REQUEST_LOG)]
        return [one["purpose"] for one in found if one["case"] == name]

    def lines(self, name: str) -> list[str]:
        """The lines of a log that a worker writes."""
        path = self.folder / name
        return path.read_text(encoding="utf-8").splitlines() if path.exists() else []

    def scores(self, view: CaseView) -> list[tuple[str, bool]]:
        """Names and values of the scores recorded on a case's trace."""
        found = [json.loads(line) for line in self.lines("scores.jsonl")]
        return [(name, value) for trace, name, value in found if trace == view.trace_id]

    def spans(self, run_id: str, name: str) -> list[StoredSpan]:
        """The stored spans of a case."""
        engine = open_store(self.settings.telemetry_db_path)
        try:
            return read_spans(engine, run_id=run_id, case_id=f"case-{name}")
        finally:
            engine.dispose()

    def guardrails(self, run_id: str, name: str) -> list[str]:
        """The guardrail rows of a case as `place/rule/action`."""
        found = self.rows(store.guardrail_events, run_id=run_id, case_id=f"case-{name}")
        return [f"{row['place']}/{row['rule']}/{row['action']}" for row in found]

    # DBOS

    def dbos(self) -> DBOSClient:
        """A client of the DBOS database, for reading."""
        return DBOSClient(
            system_database_url=f"sqlite:///{self.settings.dbos_db_path.as_posix()}",
            retry_connection_errors=False,
        )

    def status(self, workflow_id: str) -> str | None:
        """The status of a workflow, or `None` if DBOS does not have it."""
        client = self.dbos()
        try:
            found = client.list_workflows(workflow_ids=[workflow_id])
        finally:
            client.destroy()
        return found[0].status if found else None

    def wait_success(self, workflow_id: str) -> None:
        """Wait for a workflow to end as it should."""
        wait_until(
            lambda: self.status(workflow_id) not in (None, "ENQUEUED", "PENDING"), workflow_id
        )
        assert self.status(workflow_id) == "SUCCESS"

    def steps(self, workflow_id: str) -> set[int]:
        """The numbers of the steps that DBOS has a checkpoint of."""
        client = self.dbos()
        try:
            return {step["function_id"] for step in client.list_workflow_steps(workflow_id)}
        finally:
            client.destroy()

    def committed_steps(self, workflow_id: str) -> set[int]:
        """The steps whose transaction in the application database was committed."""
        query = sa.text("SELECT step_id FROM datasource_outputs WHERE workflow_id = :id")
        with self.engine.connect() as connection:
            return set(connection.execute(query, {"id": workflow_id}).scalars())


def case_target(run_id: str, name: str) -> str:
    """The audit target and workflow ID of a case."""
    return case_workflow_id(run_id, f"case-{name}")
