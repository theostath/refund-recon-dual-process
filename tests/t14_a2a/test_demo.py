"""`recon demo-a2a`: its command line, and the demo itself with a worker whose models are fake."""

import os
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from t13_support import SECRETS, check_text, end_worker, spellings
from t14_cases import PERSON
from t14_demo import DEMO_ERROR

from recon import store
from recon.cli import main
from recon.config import Settings
from recon.worker import running_worker

DEMOS = ("asked", "sure", "no money", "no answers")
DEMO_SECONDS = 150  # reached only by a failure
RECON = "import sys; from recon.cli import main; sys.exit(main())"


@dataclass(frozen=True)
class Ended:
    """A demo that has ended in a process of its own."""

    folder: Path
    code: int
    out: str
    err: str

    @property
    def settings(self) -> Settings:
        """The data folder that it made: the only one, and nothing is beside it."""
        assert [one.name for one in (self.folder / "data").iterdir()] == ["demo"]
        (found,) = (self.folder / "data" / "demo").iterdir()
        return Settings(RECON_DATA_DIR=found)

    @property
    def workers(self) -> list[str]:
        """The process IDs of its workers, oldest first."""
        found = sorted(one.name for one in (self.folder / "log" / "processes").iterdir())
        return [name.split("-")[1] for name in found]

    def rows(self, table: sa.Table) -> list[dict[str, Any]]:
        """The rows of a table."""
        engine = store.make_engine(self.settings.app_db_path)
        try:
            with store.read_session(engine) as session:
                return [dict(row) for row in session.execute(sa.select(table)).mappings()]
        finally:
            engine.dispose()


@pytest.fixture(scope="module")
def demos(tmp_path_factory: pytest.TempPathFactory) -> Iterator[dict[str, Ended]]:
    """Some demos at once, as each spends most of its time on starting workers."""
    script = str(Path(__file__).with_name("t14_demo.py"))
    folders = {name: tmp_path_factory.mktemp("demo") for name in DEMOS}
    processes = {}
    for name, folder in folders.items():
        (folder / "log").mkdir()
        (folder / "answers").mkdir()
        if name == "no answers":
            arguments = [
                "-c",
                RECON,
                "demo-a2a",
                "--check",
                "--recordings",
                str(folder / "answers"),
            ]
        else:
            arguments = [script, str(folder / "data"), str(folder / "log"), name]
        processes[name] = subprocess.Popen(
            [sys.executable, *arguments],
            cwd=folder,
            env=os.environ | {"RECON_DATA_DIR": str(folder / "data")},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
    try:
        ended = {}
        for name, process in processes.items():
            out, err = process.communicate(timeout=DEMO_SECONDS)
            ended[name] = Ended(folders[name], process.returncode, out, err)
        yield ended
    finally:
        for process in processes.values():
            process.kill()
            process.communicate()
        for folder in folders.values():
            for data in (folder / "data").glob("demo/*"):
                end_worker(Settings(RECON_DATA_DIR=data))


# The command


@pytest.mark.parametrize("check", [True, False])
def test_the_command_never_costs_anything(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, check: bool
) -> None:
    """Whatever the environment says, the answers are replayed and no key is handed on."""
    from recon.cli import demo_a2a

    given: list[Any] = []
    monkeypatch.setattr(
        demo_a2a, "run_demo", lambda settings, **named: given.append((settings, named))
    )
    for name, value in SECRETS.items():
        monkeypatch.setenv(name.upper(), value)
    monkeypatch.setenv("MODEL_MODE", "live")
    monkeypatch.setenv("THRESHOLDS__CONFIDENCE", "nonsense")
    monkeypatch.setenv("RECON_DATA_DIR", str(tmp_path / "data"))
    answers = tmp_path / "answers"
    arguments = ["demo-a2a", "--recordings", str(answers), *(["--check"] if check else [])]
    assert main(arguments) == 0
    ((settings, named),) = given
    assert settings.model_mode == "replay"
    assert settings.data_dir == tmp_path / "data"
    assert all(getattr(settings, name) is None for name in SECRETS)
    assert (named["check"], named["recordings"]) == (check, answers)


# The demos


@pytest.mark.integration
def test_the_command_without_saved_answers(demos: dict[str, Ended]) -> None:
    """The real worker with its real detector: one line says why, and no worker is left."""
    demo = demos["no answers"]
    assert demo.code == 1, demo.err
    (line,) = demo.err.splitlines()
    assert line.startswith("recon: ")
    check_text(demo.out + demo.err, spellings(demo.folder))
    assert running_worker(demo.settings) is None
    assert [row["case_id"] for row in demo.rows(store.cases)] == ["case-f3f649a4"]
    assert demo.rows(store.ledger) == []


@pytest.mark.integration
def test_the_demo_ends_with_one_ledger_row(demos: dict[str, Ended]) -> None:
    """AC-34: from the Agent Card through a killed worker to the posted correction."""
    demo = demos["asked"]
    assert (demo.code, demo.err) == (0, "")
    assert running_worker(demo.settings) is None
    assert len(set(demo.workers)) == 2

    (case,) = demo.rows(store.cases)
    assert case["state"] == "posted"
    assert len(demo.rows(store.ledger)) == 1
    (request,) = demo.rows(store.client_requests)
    assert (request["interface"], request["outcome"]) == ("a2a", None)
    (decision,) = demo.rows(store.decisions)
    (client,) = demo.rows(store.clients)
    assert decision["decided_by"] != f"user:{client['owner_id']}"
    assert [point["cleared_at"] is not None for point in demo.rows(store.crash_points)] == [True]
    lost = [one for one in demo.rows(store.attempts) if one["cost_nusd"] is None]
    assert [one["purpose"] for one in lost] == ["system2"]

    hidden = [*spellings(demo.folder), *SECRETS.values(), PERSON, "PERSON_", "scrypt$"]
    check_text(demo.out, hidden)
    told = ("case-asked", "AUTH_REQUIRED", "COMPLETED", *demo.workers)
    for text in told:  # so also the worker that was killed and the next one
        assert text in demo.out, text


@pytest.mark.integration
def test_the_demo_says_so_if_no_worker_was_killed(demos: dict[str, Ended]) -> None:
    """Jev is sure about this case, so System 2 is never asked; that must not count as a demo."""
    demo = demos["sure"]
    assert demo.code == DEMO_ERROR, demo.err
    assert running_worker(demo.settings) is None
    assert demo.rows(store.ledger) == []


@pytest.mark.integration
def test_the_demo_says_so_if_nothing_was_posted(demos: dict[str, Ended]) -> None:
    """The approved proposal moves no money, so all went well but there is nothing to show."""
    demo = demos["no money"]
    (case,) = demo.rows(store.cases)
    assert case["state"] == "closed_no_correction"
    assert demo.rows(store.ledger) == []
    assert demo.code == DEMO_ERROR, demo.err
    assert running_worker(demo.settings) is None
