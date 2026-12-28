"""`recon serve` as a process of its own, with a real socket and the real `recon worker`."""

import re
import socket
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Self

import httpx2
import pytest
from t12_support import COOKIE, end_worker, wait_until

from recon import cli
from recon.config import Settings
from recon.facts import compute_facts
from recon.generate import load_served
from recon.worker import running_worker

pytestmark = pytest.mark.integration

PROGRAM = Path(__file__).with_name("t12_serve.py")


class Console:
    """A `recon serve` process, and a browser that is signed in to it."""

    def __init__(self, folder: Path, *arguments: str) -> None:
        self.stop_file = folder / f"stop-{len(list(folder.iterdir()))}"
        self.output, self.errors = folder / "out.txt", folder / "errors.txt"
        with self.output.open("w") as output, self.errors.open("w") as errors:
            self.process = subprocess.Popen(
                [sys.executable, str(PROGRAM), str(self.stop_file), "serve", *arguments],
                cwd=folder,
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=errors,
            )
        # A kept connection can be closed by the server just as the next request goes out.
        self.client = httpx2.Client(trust_env=False, timeout=60, headers={"Connection": "close"})

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_error: object) -> None:
        self.client.close()
        self.stop_file.touch()
        self.process.wait(60)

    def line(self, label: str) -> str:
        """The rest of the line with this label, once it is printed."""

        def found() -> list[str]:
            text = self.output.read_text(encoding="utf-8")
            return re.findall(rf"^{label}: (.*)\n", text, re.MULTILINE)

        wait_until(lambda: found() or self.process.poll() is not None, f"the line {label}")
        assert found(), self.errors.read_text(encoding="utf-8")
        return found()[0]

    def ask(self, path: str, json: object = None) -> Any:  # noqa: ANN401 - JSON
        """A request that must work; with a body it is a POST."""
        address = self.line("Console")
        method = "GET" if json is None else "POST"
        answer = self.client.request(
            method,
            address + path,
            json=json,
            headers={"Origin": address} if json is not None else {},
        )
        assert answer.status_code == 200, answer.text
        return answer.json()

    def sign_in(self, name: str, password: str) -> None:
        """Sign in; the client keeps the cookie."""
        self.ask("/api/sign-in", {"username": name, "password": password})
        assert self.client.cookies[COOKIE]

    def interrupt(self) -> int:
        """Press Ctrl+C; gives the exit code."""
        self.stop_file.touch()
        return self.process.wait(60)


@pytest.fixture
def settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Settings]:
    """The settings of the processes, which need no key."""
    monkeypatch.setenv("RECON_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("MODEL_MODE", "replay")
    monkeypatch.setenv("PYTHONUTF8", "1")
    found = Settings()
    yield found
    end_worker(found)


def test_from_the_first_start_to_the_second_console(
    tmp_path: Path, settings: Settings, capsys: pytest.CaptureFixture[str]
) -> None:
    clear = next(case.id for case in load_served() if compute_facts(case).clear_match)
    with Console(tmp_path, "--port", "0") as first:
        assert first.line("Mode") == "replay"
        address = first.line("Console")
        assert re.fullmatch(r"http://127\.0\.0\.1:[1-9]\d+", address)
        process_id = running_worker(settings)
        assert first.line("Worker") == f"process {process_id}, started"
        assert "recon users demo" in first.errors.read_text(encoding="utf-8")
        capsys.readouterr()
        assert cli.main(["users", "create", "somebody", "--role", "operator"]) == 0
        password = capsys.readouterr().out.split()[2]
        first.sign_in("somebody", password)
        assert len(first.ask("/api/options")["case_ids"]) == 70
        first.ask("/api/runs", {"case_ids": [clear]})

        def state() -> str:
            return str(first.ask("/api/cases")["cases"][0]["state"])

        wait_until(lambda: state() == "closed_match", "the end of the case")
        for host in ("evil.example", "127.0.0.1:8000"):
            answer = first.client.get(f"{address}/api/me", headers={"Host": host})
            assert (answer.status_code, answer.json()["error"]["code"]) == (400, "host")
        assert first.interrupt() == 0
        errors = first.errors.read_text(encoding="utf-8")
        assert f"process {process_id}" in errors
        assert "Traceback" not in errors
    assert running_worker(settings) == process_id, "the worker ended with its console"

    # The next console takes the worker over, although it would start none.
    with Console(tmp_path, "--port", "0", "--no-worker") as second:
        assert second.line("Worker") == f"process {process_id}, already running"
        second.sign_in("somebody", password)
        assert "recon users demo" not in second.errors.read_text(encoding="utf-8")
        assert second.ask("/api/cases")["cases"][0]["case_id"] == clear
        assert second.ask("/api/worker/kill", {}) == {"process_id": process_id}
        assert running_worker(settings) is None
        assert second.interrupt() == 0
    printed = [
        path.read_text(encoding="utf-8", errors="replace")
        for path in (second.output, second.errors, settings.data_dir / "worker.log")
    ]
    assert not [text for text in printed if password in text or "Traceback" in text]


@pytest.mark.usefixtures("settings")
def test_every_case_that_replay_offers_can_be_replayed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["users", "create", "somebody", "--role", "operator"]) == 0
    password = capsys.readouterr().out.split()[2]
    with Console(tmp_path, "--port", "0") as console:
        console.sign_in("somebody", password)
        options = console.ask("/api/options")
        clear, saved = options["clear_case_ids"], options["saved_case_ids"]
        assert len(clear) == 40
        assert len(saved) == 4
        assert not set(clear) & set(saved)
        console.ask("/api/runs", {"case_ids": [*clear, *saved]})

        def rows() -> list[dict[str, Any]]:
            found: list[dict[str, Any]] = console.ask("/api/cases")["cases"]
            return found

        busy = {"queued", "investigating"}
        wait_until(lambda: not busy & {row["state"] for row in rows()}, "the end of the run")
        ended = {row["case_id"]: row for row in rows()}
        assert ended.keys() == {*clear, *saved}
        assert {ended[name]["state"] for name in clear} == {"closed_match"}
        assert {ended[name]["attempts"] for name in clear} == {0}
        assert [name for name in saved if ended[name]["cause"] == "workflow_error"] == []
        assert all(ended[name]["attempts"] for name in saved)
        assert console.interrupt() == 0


@pytest.mark.usefixtures("settings")
def test_nothing_is_said_about_a_folder_of_ones_own(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["users", "create", "somebody", "--role", "operator"]) == 0
    password = capsys.readouterr().out.split()[2]
    arguments = ("--port", "0", "--no-worker", "--recordings", str(tmp_path))
    with Console(tmp_path, *arguments) as console:
        console.sign_in("somebody", password)
        assert console.ask("/api/options")["saved_case_ids"] is None
        assert console.interrupt() == 0


def test_looking_only_and_a_port_that_is_taken(tmp_path: Path, settings: Settings) -> None:
    looking, refused = tmp_path / "looking", tmp_path / "refused"
    looking.mkdir()
    refused.mkdir()
    with socket.create_server(("127.0.0.1", 0)) as taken:
        port = str(taken.getsockname()[1])
        with Console(looking, "--port", "0", "--no-worker") as only:
            other = Console(refused, "--port", port)
            assert only.line("Worker") == "none"
            only.line("Console")
            assert other.process.wait(60) not in (0, None)
            other.client.close()
    lines = other.errors.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    assert port in lines[0]
    assert running_worker(settings) is None
    assert not settings.dbos_db_path.exists()
