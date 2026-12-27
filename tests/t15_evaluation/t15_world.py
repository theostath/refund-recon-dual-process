"""One evaluation of a test: its data folder, its databases, its manifest and its commands."""

import contextlib
import io
import json
import os
import re
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NoReturn
from unittest import mock

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session
from t15_cases import Item, write_folder

from recon import store

PROGRAM = Path(__file__).with_name("t15_eval.py")
LOG = "requests.jsonl"
DEADLINE = 60  # seconds; reached only by a failure
TYPESAFE_KEY = "ts-key-7f3a91"
OPENROUTER_KEY = "sk-or-v1-5c20de"
DOLLAR = 1_000_000_000


@dataclass(frozen=True)
class Done:
    """What a command gave."""

    code: int
    out: str
    err: str


BEGUN: list[str] = []  # the workers that the last command in this process wanted to start


def _refuse_worker(*_arguments: object, **_named: object) -> NoReturn:
    BEGUN.append("worker")
    raise AssertionError("no worker may start here")


@contextmanager
def no_worker() -> Iterator[None]:
    """Refuse and note every start of a worker, wherever `run_worker` was imported to.

    There is one stand-in for all commands, because a module that is first imported by one of them
    keeps it. A live command ends its process with `os._exit`, which here would end the tests.
    """
    from recon import worker

    BEGUN.clear()
    real = worker.run_worker
    with pytest.MonkeyPatch.context() as patch:
        for name, module in list(sys.modules.items()):
            if name.startswith("recon.") and getattr(module, "run_worker", None) is real:
                patch.setattr(module, "run_worker", _refuse_worker)
        patch.setattr(os, "_exit", sys.exit)
        yield


class World:
    """A folder with everything that an evaluation reads and writes."""

    def __init__(
        self, folder: Path, *, development: Sequence[Item] = (), test: Sequence[Item] = ()
    ) -> None:
        self.folder = folder
        self.var = folder / "var"
        self.data = folder / "data"
        self.manifest = folder / "repo" / "evaluation" / "manifest.json"
        self.processes: list[subprocess.Popen[str]] = []
        self._engines: dict[Path, sa.Engine] = {}
        write_folder(self.data, development=development, test=test)
        self.environment = {
            "RECON_DATA_DIR": str(self.var),
            "TYPESAFE_API_KEY": TYPESAFE_KEY,
            "OPENROUTER_API_KEY": OPENROUTER_KEY,
        }

    # Databases

    @property
    def database(self) -> Path:
        """The evaluation's own application database."""
        return self.var / "evaluation" / "application.sqlite"

    def engine(self, path: Path | None = None) -> sa.Engine:
        """A database of this world, made if it is missing."""
        path = path or self.database
        if path not in self._engines:
            self._engines[path] = store.make_engine(path)
            store.init_db(self._engines[path])
        return self._engines[path]

    @contextmanager
    def writing(self, path: Path | None = None) -> Iterator[Session]:
        """A transaction on a database."""
        with store.write_session(self.engine(path)) as session:
            yield session

    @contextmanager
    def trying(self) -> Iterator[Session]:
        """A transaction on the evaluation's database that is undone afterwards."""
        with Session(self.engine()) as session:
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
            yield session
            session.rollback()

    def rows(self, table: sa.Table) -> list[dict[str, Any]]:
        """The rows of a table of the evaluation's database, in the order they were written."""
        with store.read_session(self.engine()) as session:
            query = sa.select(table).order_by(sa.text("rowid"))
            return [dict(row) for row in session.execute(query).mappings()]

    def spend(self, nusd: int | None, *, path: Path | None = None, reserve: int = 0) -> None:
        """An earlier live call that cost this much, or whose cost is unknown."""
        with self.writing(path) as session:
            count = session.scalar(sa.select(sa.func.count()).select_from(store.attempts))
            session.execute(
                sa.insert(store.attempts).values(
                    id=f"earlier-{count}",
                    workflow_id="earlier",
                    purpose="system1",
                    turn=0,
                    revision=0,
                    output_try=0,
                    request_hash="h",
                    attempt_number=count,
                    process_id=1,
                    mode="live",
                    status="completed",
                    provider="typesafe",
                    model="jev-1.16.0",
                    reserve_nusd=reserve,
                    cost_nusd=nusd,
                    started_at=1,
                )
            )

    # Commands

    def run(self, *arguments: str, **environment: str) -> Done:
        """Run `recon` with these arguments in this process, where no worker may start.

        A command that should have refused would otherwise try for minutes to reach the providers.
        """
        begun, done = self._run(arguments, environment)
        assert not begun, f"the command went on to its worker: {arguments}"
        return done

    def goes_on(self, *arguments: str, **environment: str) -> Done:
        """Run `recon eval`, which must get as far as its worker; no worker starts."""
        begun, done = self._run(("eval", *arguments, *self.places), environment)
        assert begun, f"the command did not go on: {done}"
        return done

    def _run(
        self, arguments: tuple[str, ...], environment: dict[str, str]
    ) -> tuple[list[str], Done]:
        """Whether a worker was to start, and what the command gave."""
        from recon.cli import main

        out, err = io.StringIO(), io.StringIO()
        with (
            no_worker(),
            mock.patch.dict(os.environ, self.environment | environment),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            try:
                code = main(arguments)
            except SystemExit as error:
                code = error.code if isinstance(error.code, int) else 1
        return list(BEGUN), Done(code, out.getvalue(), err.getvalue())

    def eval(self, *arguments: str, **environment: str) -> Done:
        """Run `recon eval` on this world's data and manifest."""
        return self.run("eval", *arguments, *self.places, **environment)

    @property
    def places(self) -> tuple[str, ...]:
        """The options that lead a command to this world."""
        return ("--data", str(self.data), "--manifest", str(self.manifest))

    def start(self, *arguments: str, trouble: dict[str, str] | None = None) -> "Process":
        """Run `recon eval` in a process of its own, whose providers are fake."""
        plan = {
            "folder": str(self.folder),
            "arguments": ["eval", *arguments, *self.places],
            "trouble": trouble or {},
        }
        process = Process(self.folder, len(self.processes), plan, self.environment)
        self.processes.append(process.popen)
        return process

    def log(self) -> list[dict[str, Any]]:
        """What the fake providers were asked, and when the truth was opened, in order."""
        path = self.folder / LOG
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    # The manifest

    def git(self, *arguments: str) -> None:
        """Run git in the small repository that holds the manifest."""
        identity = ("-c", "user.name=t", "-c", "user.email=t@example.invalid")
        repository = self.folder / "repo"
        repository.mkdir(exist_ok=True)
        subprocess.run(
            ["git", *identity, "-c", "commit.gpgsign=false", *arguments],  # noqa: S607
            cwd=repository,
            check=True,
            capture_output=True,
        )

    def commit(self) -> None:
        """Commit the manifest as it is now."""
        if not (self.folder / "repo" / ".git").exists():
            self.git("init", "--quiet")
        self.git("add", "--all")
        self.git("commit", "--quiet", "--message", "test: freeze")

    def close(self) -> None:
        """End what is left of this world."""
        for process in self.processes:
            if process.poll() is None:
                process.kill()
            process.wait()
        for engine in self._engines.values():
            engine.dispose()


class Process:
    """An evaluation in its own process, whose first line of output is its process ID.

    On Windows the Python of a virtual environment is a launcher that runs the real one as its
    child, so the ID that `Popen` gives is not the evaluation's.
    """

    def __init__(
        self, folder: Path, number: int, plan: dict[str, Any], environment: dict[str, str]
    ) -> None:
        self.paths = [folder / f"eval-{number}.{name}" for name in ("out", "err")]
        with self.paths[0].open("w") as out, self.paths[1].open("w") as err:
            self.popen = subprocess.Popen(
                [sys.executable, str(PROGRAM), json.dumps(plan)],
                cwd=folder,
                env=os.environ | environment | {"PYTHONUTF8": "1"},
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=err,
                text=True,
            )

    def text(self, index: int = 0) -> str:
        """What the process printed: 0 for stdout, 1 for stderr."""
        return self.paths[index].read_text(encoding="utf-8", errors="replace")

    def done(self) -> Done:
        """Wait for the process to end by itself."""
        try:
            code = self.popen.wait(DEADLINE)
        except subprocess.TimeoutExpired:
            raise AssertionError(f"it did not end: {self.text()}{self.text(1)}") from None
        return Done(code, self.text().partition("\n")[2], self.text(1))

    def kill(self) -> None:
        """End the process at once, as a crash would."""
        wait_until(lambda: "\n" in self.text(), "the process ID")
        os.kill(int(self.text().split("\n", 1)[0]), getattr(signal, "SIGKILL", signal.SIGTERM))
        self.popen.wait(DEADLINE)


def wait_until(condition: Callable[[], object], what: str) -> None:
    """Wait for a condition; running out of time is a failure."""
    deadline = time.monotonic() + DEADLINE
    while not condition():
        assert time.monotonic() < deadline, f"waited in vain for {what}"
        time.sleep(0.03)


PRIVATE = re.compile(
    r"case-(?!run)|c-[0-9a-f]{12}|(?:booking|payment|note|linked|settlement)-|MARKER"
    r"|[A-Za-z]:[\\/]+Users|/home/|/Users/|" + f"{TYPESAFE_KEY}|{OPENROUTER_KEY}"
)


def assert_private(text: str) -> None:
    """Nothing about a single case, no free text, no key and no home folder."""
    found = PRIVATE.search(text)
    assert found is None, f"{found.group()!r} in: {text[:2000]}"
