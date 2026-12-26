"""`recon telemetry`."""

import os
from pathlib import Path
from typing import Any

import httpx2
import pytest
from t09_support import (
    BASE_URL,
    PUBLIC_KEY,
    RUN,
    SECRET_KEY,
    Clock,
    FakeLangfuse,
    emit,
    make_sender,
    make_settings,
    parse_otlp_json,
    spans_in,
)

from recon.cli import main
from recon.outbox import Sender
from recon.telemetry import Telemetry


@pytest.fixture
def configured(monkeypatch: pytest.MonkeyPatch, langfuse: FakeLangfuse) -> None:
    """Keys in the environment, and every HTTPS request to the fake."""
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", PUBLIC_KEY)
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", SECRET_KEY)
    monkeypatch.setenv("LANGFUSE_BASE_URL", BASE_URL)
    monkeypatch.setattr(httpx2, "HTTPTransport", lambda **_arguments: langfuse.transport)


def lines(text: str) -> dict[str, str]:
    """`name: value` lines."""
    return dict(line.split(": ", 1) for line in text.splitlines() if ": " in line)


def test_status_shows_every_state(
    telemetry: Telemetry,
    langfuse: FakeLangfuse,
    clock: Clock,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("PYTEST_CURRENT_TEST")
    monkeypatch.delenv("CI", raising=False)
    langfuse.answers = [httpx2.Response(503)]
    emit("a")
    sender = make_sender(telemetry, langfuse, clock)
    sender.send_due()
    emit("b")
    emit("c")
    telemetry.record_score(trace_id="a" * 32, name="escalated", value=True)
    assert main(["telemetry", "status"]) == 0
    found = lines(capsys.readouterr().out)
    assert "503" in found.pop("last error")
    states = ("pending", "sending", "sent", "uncertain", "failed")
    assert found == {
        "delivery": "not_configured",
        "spans": "3",
        "failed writes": "0",
        **{f"spans {state}": "0" for state in states},
        **{f"scores {state}": "0" for state in states},
        "spans pending": "2",
        "spans uncertain": "1",
        "scores pending": "1",
    }


@pytest.mark.usefixtures("configured")
def test_status_on_a_new_machine(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("PYTEST_CURRENT_TEST")
    monkeypatch.delenv("CI", raising=False)
    assert main(["telemetry", "status"]) == 0
    found = lines(capsys.readouterr().out)
    assert (found["delivery"], found["spans"]) == ("on", "0")
    assert "last error" not in found


def test_export_to_a_file_and_to_standard_output(
    telemetry: Telemetry, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    emit("a", note="Επιστροφή")
    emit("b")
    assert telemetry.failed_writes == 0
    target = tmp_path / "spans.jsonl"
    assert main(["telemetry", "export", "--output", str(target)]) == 0
    capsys.readouterr()
    assert main(["telemetry", "export"]) == 0
    printed = capsys.readouterr().out
    content = target.read_bytes()
    assert b"\r" not in content
    assert content.decode("utf-8") == printed
    spans = [spans_in(parse_otlp_json(line))[0] for line in content.splitlines()]
    assert [span.name for span in spans] == ["a", "b"]
    assert any(item.value.string_value == "Επιστροφή" for item in spans[0].attributes)


@pytest.mark.usefixtures("configured")
def test_compare_langfuse_lists_what_does_not_match(
    langfuse: FakeLangfuse,
    telemetry: Telemetry,
    sender: Sender,
    capsys: pytest.CaptureFixture[str],
) -> None:
    first = emit("a")
    sender.send_due()
    command = ["telemetry", "compare-langfuse", "--run", RUN]
    assert main(command) == 0
    found = lines(capsys.readouterr().out)
    assert found["matching"] == "1"
    assert {found[name] for name in ("doubled", "uncertain", "missing", "cost_differs")} == {"0"}
    second = emit("b")
    langfuse.observations *= 2
    assert main(command) != 0
    out = capsys.readouterr().out
    found = lines(out)
    assert (found["matching"], found["doubled"], found["missing"]) == ("0", "1", "1")
    assert first in out
    assert second in out
    assert telemetry.failed_writes == 0


@pytest.mark.usefixtures("configured")
@pytest.mark.parametrize("answer", [401, "unknown run"])
def test_compare_langfuse_explains_a_failure_in_one_line(
    langfuse: FakeLangfuse,
    telemetry: Telemetry,
    capsys: pytest.CaptureFixture[str],
    answer: Any,  # noqa: ANN401 - a status or a word
) -> None:
    emit("a")
    if answer == 401:
        langfuse.answers = [httpx2.Response(401, json={"message": SECRET_KEY})]
    run = RUN if answer == 401 else "run-unknown"
    assert main(["telemetry", "compare-langfuse", "--run", run]) != 0
    captured = capsys.readouterr()
    assert len(captured.err.splitlines()) == 1
    assert ("401" if answer == 401 else run) in captured.err
    assert SECRET_KEY not in captured.err + captured.out
    assert telemetry.failed_writes == 0


def test_compare_langfuse_needs_keys(capsys: pytest.CaptureFixture[str]) -> None:
    assert make_settings().langfuse_public_key is not None
    assert "LANGFUSE_PUBLIC_KEY" not in os.environ
    assert main(["telemetry", "compare-langfuse", "--run", RUN]) != 0
    assert "LANGFUSE_PUBLIC_KEY" in capsys.readouterr().err
