"""One worker at a time, whoever starts it, and a kill that finds only that one (AC-20)."""

import json
import os
import sys
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from typing import Any

import pytest
from t12_support import SECRETS, Bystander, World, wait_until

from recon import worker
from recon.config import Settings
from recon.worker import running_worker

# The program writes down what it was given, and ends without ever being a worker.
WITNESS = """
import json, os, sys
given = {"environment": dict(os.environ), "folder": os.getcwd(), "arguments": sys.argv[1:]}
open(sys.argv[1], "w", encoding="utf-8").write(json.dumps(given))
print("the output", file=sys.stderr)
sys.exit(3)
"""


@pytest.mark.integration
def test_many_starts_leave_one_worker(
    worlds: Callable[..., World], monkeypatch: pytest.MonkeyPatch
) -> None:
    from recon import supervisor

    world, other = worlds("one", real_workers=True), worlds("two", real_workers=True)
    # Two consoles on one folder, one of them asked through its page, by two people at once.
    second = world.new_supervisor()
    people = [world.sign_in("operator"), world.sign_in("owner")]
    ready = Barrier(5)

    def press(number: int) -> tuple[int, bool]:
        ready.wait()
        found = people[number].do("/api/worker/restart")
        return found["process_id"], found["started"]

    def start(_number: int) -> tuple[int, bool]:
        ready.wait()
        found = second.start()
        return found.process_id, found.new

    def start_other(_number: int) -> tuple[int, bool]:
        ready.wait()
        found = other.supervisor.start()
        return found.process_id, found.new

    with ThreadPoolExecutor(5) as pool:
        tasks: list[Any] = [press, press, start, start, start_other]
        numbers = [0, 1, 0, 1, 0]
        waiting = [pool.submit(*task) for task in zip(tasks, numbers, strict=True)]
        *ours, theirs = [one.result() for one in waiting]
    process_id = running_worker(world.settings)
    assert process_id is not None
    assert {found for found, _ in ours} == {process_id}
    assert [new for _, new in ours].count(True) == 1
    # Nothing is left that could still become a second one.
    log = world.processes()
    assert set(log["started"]) - set(log["refused"]) == {process_id}
    assert theirs == (running_worker(other.settings), True)

    # A console that starts beside a running worker takes it over.
    world.reopen()
    assert world.supervisor.running() == process_id
    operator = world.sign_in("operator")
    assert operator.read("/api/summary")["worker"] == {"process_id": process_id}
    assert operator.do("/api/worker/restart") == {"process_id": process_id, "started": False}
    assert world.processes() == log, "a process was started although a worker runs"

    # Kill: while the lock file still names somebody else, and beside other processes.
    with Bystander() as bystander:
        looks: list[int | None] = []

        def outdated_at_first(settings: Settings) -> int | None:
            looks.append(running_worker(settings))
            return bystander.process_id if len(looks) == 1 else looks[-1]

        monkeypatch.setattr(supervisor, "running_worker", outdated_at_first)
        assert world.supervisor.kill() == process_id
        assert running_worker(world.settings) is None
        assert len(looks) > 1
        assert bystander.lives()
    monkeypatch.undo()
    assert running_worker(other.settings) == theirs[0]
    with pytest.raises(supervisor.NoWorker):
        world.supervisor.kill()
    assert other.supervisor.kill() == theirs[0]
    wait_until(lambda: running_worker(other.settings) is None, "the end of the other worker", 1)


@pytest.mark.integration
def test_a_lock_file_that_is_left_over_names_nobody(tmp_path: Path) -> None:
    from recon.supervisor import NoWorker, Supervisor

    settings = Settings(RECON_DATA_DIR=tmp_path)
    with Bystander() as bystander:
        worker._lock_path(settings).write_text(str(bystander.process_id), encoding="ascii")
        supervisor = Supervisor(settings)
        assert supervisor.running() is None
        with pytest.raises(NoWorker):
            supervisor.kill()
        assert bystander.lives()


@pytest.mark.integration
@pytest.mark.parametrize("mode", ["live", "replay"])
def test_what_a_worker_is_given(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
    from recon.supervisor import Supervisor, WorkerFailed

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SOMETHING_ELSE", "stays")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-of-the-environment")
    monkeypatch.setenv("SYSTEM2__MODEL", "openai/gpt-6.1-terra")
    (tmp_path / "data").mkdir()
    log = tmp_path / "data" / "worker.log"
    log.write_text("earlier\n", encoding="utf-8")
    settings = Settings(RECON_DATA_DIR=Path("data"), model_mode=mode, budget_usd="1.5", **SECRETS)
    seen = tmp_path / "seen.json"
    supervisor = Supervisor(settings, command=[sys.executable, "-c", WITNESS, str(seen)])
    with pytest.raises(WorkerFailed) as failure:
        supervisor.start()
    assert str(tmp_path) not in str(failure.value)
    assert supervisor.running() is None

    given = json.loads(seen.read_text(encoding="utf-8"))
    environment = {name.upper(): value for name, value in given["environment"].items()}
    assert given["arguments"] == [str(seen)]
    assert os.path.samefile(given["folder"], tmp_path / "data")
    assert Path(environment["RECON_DATA_DIR"]).is_absolute()
    assert os.path.samefile(environment["RECON_DATA_DIR"], tmp_path / "data")
    assert environment["MODEL_MODE"] == mode
    assert environment["SOMETHING_ELSE"] == "stays"
    assert "SYSTEM2__MODEL" not in environment  # a run brings its own
    keys = {name.upper(): value for name, value in SECRETS.items()}
    if mode == "live":
        assert environment["BUDGET_USD"] == "1.5"
        assert {name: environment.get(name) for name in keys} == keys
    else:
        assert not keys.keys() & environment.keys()
        assert "SECRET" not in seen.read_text(encoding="utf-8")
    text = log.read_text(encoding="utf-8")
    assert text.startswith("earlier\n")
    assert "the output" in text


@pytest.mark.integration
def test_a_program_that_does_not_exist_is_a_failure(tmp_path: Path) -> None:
    from recon.supervisor import Supervisor, WorkerFailed

    supervisor = Supervisor(
        Settings(RECON_DATA_DIR=tmp_path / "new"), command=[str(tmp_path / "nothing")]
    )
    with pytest.raises(WorkerFailed) as failure:
        supervisor.start()
    assert str(tmp_path) not in str(failure.value)
