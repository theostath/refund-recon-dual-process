"""One run of `recon demo` in its own process: what it printed, started and saved."""

import hashlib
import json
import os
import re
import signal
import subprocess
import sys
from collections.abc import Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from dbos import DBOSClient, WorkflowStatus
from pydantic import SecretStr
from t11_fake import CLEAR, DEMO_SET, JEV_KEY, OPENROUTER_KEY, FakeProviders

from recon import store
from recon.config import Settings
from recon.domain import Handoff
from recon.facts import compute_facts
from recon.generate import load_served
from recon.models import Call, ModelAccess, choose_system2
from recon.privacy import load_detector, reduce_case
from recon.router import route
from recon.system1 import assess
from recon.system2 import investigate
from recon.telemetry import StoredSpan, open_store, read_spans
from recon.worker import running_worker

HERE = Path(__file__).parent
REPO = HERE.parents[1]
KEYS = ("LANGFUSE_SECRET_KEY", "OPENROUTER_API_KEY", "TYPESAFE_API_KEY")
DEADLINE = 150  # seconds; reached only by a failure
WIDTH = 100
_LABEL = re.compile(r"([A-Z][A-Za-z0-9 ]*): (.*)")


@dataclass(frozen=True)
class Plan:
    """One command and its surroundings."""

    arguments: tuple[str, ...] = ()
    recordings: Path | None = None
    env: Mapping[str, str] = field(default_factory=dict)
    env_file: str | None = None
    home: Path | None = None  # the folder it runs in; `None` is a new one
    data: str = "var"  # the data folder that the settings lead to
    providers: str = "none"  # or a mode of `FakeProviders`
    terminal: list[str] | None = None  # what a person types; `None` is no terminal
    interrupt: bool = False  # Ctrl+C at the first request of System 2
    sql: tuple[str, ...] = ()  # run on the new database
    disarmed: bool = False  # crash points are not armed
    broken_worker: bool = False  # ends as soon as it starts


@dataclass(frozen=True)
class Told:
    """What the output says about one case."""

    lines: list[tuple[str, str]]
    height: int

    @property
    def labels(self) -> list[str]:
        """The labels in their order, without the notes."""
        return [label for label, _ in self.lines if label != "Note"]

    def __getitem__(self, label: str) -> str:
        """The text of the only line with that label."""
        found = [text for name, text in self.lines if name == label]
        assert len(found) == 1, f"{len(found)} lines {label!r} in {self.lines}"
        return found[0]

    def number(self, label: str, before: str = "") -> int:
        """The number at the start of a text, or the one after some words in it."""
        found = re.search(rf"{before} ?(\d+)\b" if before else r"\A(\d+)\b", self[label])
        assert found, f"no number after {before!r} in {label}: {self[label]}"
        return int(found[1])


def labelled(output: str) -> list[tuple[str, str]]:
    """Labels and texts, with the indented lines that go on with a text."""
    found: list[tuple[str, str]] = []
    goes_on = False
    for line in output.splitlines():
        if match := _LABEL.fullmatch(line):
            found.append((match[1], match[2].strip()))
            goes_on = True
        elif goes_on and line[:1] == " " and line.strip():
            label, text = found[-1]
            found[-1] = (label, f"{text} {line.strip()}")
        else:
            goes_on = False
    return found


@dataclass(frozen=True)
class Finished:
    """A command that has ended."""

    code: int
    out: str
    err: str
    data: Path  # the data folder of the person's settings
    log: Path
    demo: Path | None  # the folder that this command made
    worker_left: int | None  # the process ID of a worker that outlived the command
    files_before: dict[str, str]  # digests of the files in the data folder
    files_after: dict[str, str]

    # What it printed

    def shown(self) -> str:
        """Everything, for a failure's message."""
        return f"exit code {self.code}\n{self.out}\n--- stderr\n{self.err}"

    def head(self) -> dict[str, str]:
        """The labelled lines before the first case."""
        return dict(labelled(re.split(r"^Case: ", self.out, maxsplit=1, flags=re.M)[0]))

    def cases(self) -> list[Told]:
        """What it says about each case, in order."""
        blocks = re.split(r"^(?=Case: )", self.out, flags=re.M)[1:]
        blocks = [re.split(r"^(?:Saved in|OK|FAILED): ", one, flags=re.M)[0] for one in blocks]
        return [Told(labelled(one), len(one.rstrip().splitlines())) for one in blocks]

    def case(self, case_id: str) -> Told:
        """What it says about a case that it tells once."""
        (found,) = [told for told in self.cases() if case_id in told["Case"]]
        return found

    def expectations(self) -> dict[str, list[str]]:
        """The names that hold and those that failed, with the text of each failure."""
        lines = labelled(self.out)
        result: dict[str, list[str]] = {text: [] for label, text in lines if label == "OK"}
        for label, text in lines:
            if label == "FAILED":
                name, _, what = text.partition(": ")
                assert name not in result or result[name], f"{name} both holds and failed"
                result.setdefault(name, []).append(what)
        return result

    # What it started

    def _lines(self, name: str) -> list[Any]:
        path = self.log / name
        text = path.read_text(encoding="utf-8") if path.exists() else ""
        return [json.loads(line) for line in text.splitlines()]

    @property
    def workers(self) -> list[int]:
        """The process IDs of the workers, in the order they started."""
        return [one["pid"] for one in self._lines("processes.jsonl") if "worker" in one["argv"]]

    @property
    def command_lines(self) -> str:
        """The command lines of all processes."""
        return json.dumps([one["argv"] for one in self._lines("processes.jsonl")])

    @property
    def network(self) -> list[Any]:
        """Every try to reach a real service."""
        return self._lines("network.jsonl")

    @property
    def requests(self) -> list[dict[str, Any]]:
        """What the fake providers received."""
        return self._lines("requests.jsonl")

    @property
    def worker_keys(self) -> list[list[str]]:
        """The names of the keys that each worker had in its environment."""
        return self._lines("worker-keys.jsonl")

    # What it saved

    @property
    def settings(self) -> Settings:
        """Settings with this command's data folder."""
        assert self.demo is not None, self.shown()
        return Settings(RECON_DATA_DIR=self.demo)

    def rows(self, table: sa.Table, **where: object) -> list[dict[str, Any]]:
        """The rows of a table, in the order they were written."""
        query = sa.select(table).order_by(sa.text("rowid"))
        for column, value in where.items():
            query = query.where(table.c[column] == value)
        engine = store.make_engine(self.settings.app_db_path)
        try:
            with store.read_session(engine) as session:
                return [dict(row) for row in session.execute(query).mappings()]
        finally:
            engine.dispose()

    def role_of(self, actor: str) -> str:
        """The role of the account behind an actor."""
        (user,) = self.rows(store.users, id=actor.removeprefix("user:"))
        return str(user["role"])

    def spans(self, run_id: str, case_id: str) -> list[StoredSpan]:
        """Our own spans of a case."""
        engine = open_store(self.settings.telemetry_db_path)
        try:
            found = read_spans(engine, run_id=run_id, case_id=case_id)
        finally:
            engine.dispose()
        return [span for span in found if span.scope == "recon"]

    def workflows(self) -> dict[str, WorkflowStatus]:
        """Every workflow in DBOS, by ID."""
        client = DBOSClient(
            system_database_url=f"sqlite:///{self.settings.dbos_db_path.as_posix()}",
            retry_connection_errors=False,
        )
        try:
            return {one.workflow_id: one for one in client.list_workflows()}
        finally:
            client.destroy()


def execute(folder: Path, plan: Plan) -> Finished:
    """Run the command to its end."""
    log = folder / "log"
    home = plan.home or folder / "home"
    log.mkdir(parents=True)
    home.mkdir(exist_ok=True)
    if plan.env_file is not None:
        (home / ".env").write_text(plan.env_file, encoding="utf-8")
    data = home / plan.data
    before = _digests(data)
    folders = set(data.glob("demo/*"))
    chosen = {key: value for key, value in vars(plan).items() if key in PLAN_KEYS}
    env = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join(
            [str(HERE / "t11_site"), *filter(None, [os.environ.get("PYTHONPATH")])]
        ),
        # Strict: a character that a small code page lacks would end the command.
        "PYTHONIOENCODING": "ascii",
        "T11_LOG": str(log),
        "T11_PROVIDERS": plan.providers,
        "T11_KEYS": json.dumps(KEYS),
        "T11_BROKEN_WORKER": "yes" if plan.broken_worker else "",
        "T11_PLAN": json.dumps(chosen),
        **plan.env,
    }
    recordings = () if plan.recordings is None else ("--recordings", str(plan.recordings))
    process = subprocess.Popen(
        [sys.executable, str(HERE / "t11_run.py"), "demo", *plan.arguments, *recordings],
        cwd=home,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    late = ""
    try:
        out, err = process.communicate(timeout=DEADLINE)
    except subprocess.TimeoutExpired:
        late = "\nT11: the command did not end in time"
        _end_all(log)
        out, err = process.communicate()
    made = set(data.glob("demo/*")) - folders
    assert len(made) <= 1, f"one command made {len(made)} folders"
    demo = made.pop() if made else None
    left = demo and running_worker(Settings(RECON_DATA_DIR=demo))
    if left:
        _end_all(log)
    return Finished(
        code=process.returncode,
        out=out.decode("ascii", "backslashreplace").replace("\r\n", "\n"),
        err=err.decode("ascii", "backslashreplace").replace("\r\n", "\n") + late,
        data=data,
        log=log,
        demo=demo,
        worker_left=left,
        files_before=before,
        files_after=_digests(data),
    )


PLAN_KEYS = ("terminal", "interrupt", "sql", "disarmed")


def _digests(folder: Path) -> dict[str, str]:
    """A digest of every file below a folder, by relative path."""
    return {
        path.relative_to(folder).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in folder.rglob("*")
        if path.is_file()
    }


def _end_all(log: Path) -> None:
    """Kill the processes of one run that are left, the command itself last."""
    path = log / "processes.jsonl"
    if path.exists():
        for line in reversed(path.read_text(encoding="utf-8").splitlines()):
            with suppress(OSError):
                os.kill(json.loads(line)["pid"], getattr(signal, "SIGKILL", signal.SIGTERM))


def make_recordings(folder: Path) -> None:
    """Record the demo set with the fake providers and the default settings, without a worker."""
    snapshot = Settings().snapshot()
    snapshot = choose_system2(snapshot, snapshot.system2.model)
    engine = store.make_engine(folder / "recording.sqlite")
    store.init_db(engine)
    models = ModelAccess(
        engine,
        budget=lambda: 10**12,
        typesafe_api_key=SecretStr(JEV_KEY),
        openrouter_api_key=SecretStr(OPENROUTER_KEY),
        recordings=folder / "recordings",
        record=True,
        transport=FakeProviders(lambda _name, _value: None),
    )
    detector = load_detector()
    cases = {case.id: reduce_case(case, detector).case for case in load_served()}
    for case_id in DEMO_SET:
        if case_id == CLEAR:
            continue
        case, facts = cases[case_id], compute_facts(cases[case_id])
        call = Call(workflow_id=case_id, purpose="system1", settings=snapshot)
        s1 = assess(models, call, case=case, facts=facts)
        routed = route(facts, s1, thresholds=snapshot.thresholds, limits=snapshot.limits)
        if routed.action != "system2":
            continue
        handoff = Handoff(
            case_id=case_id, facts=facts, notes=case.notes, s1=s1, reasons=routed.reasons
        )
        outcome = investigate(models, call, handoff=handoff, case=case)
        assert outcome.cause is None, outcome
    models.close()
    engine.dispose()


def one_line(text: str) -> str:
    """A text on one line, as `labelled` gives it."""
    return " ".join(text.split())


def euros(cents: int) -> str:
    """An amount as the demo writes it."""
    return f"EUR {cents / 100:.2f}"


def in_order(found: Sequence[str], *wanted: str) -> bool:
    """Whether the wanted labels occur in that order."""
    places = [found.index(one) for one in wanted if one in found]
    return len(places) == len(wanted) and places == sorted(places)
