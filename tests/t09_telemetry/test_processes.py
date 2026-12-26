"""Real processes: two writers, two senders, a killed worker, and DBOS's own spans."""

import subprocess
import sys
from pathlib import Path

import pytest
import sqlalchemy as sa
from t09_support import (
    CASE,
    RUN,
    Clock,
    FakeLangfuse,
    add_case,
    attributes_of,
    emit,
    exported_spans,
    make_sender,
    make_settings,
    row_count,
    span_states,
)
from t09_worker import EXIT_CODE

from recon import store, tracing
from recon.telemetry import Telemetry, open_store, read_spans, read_status, save_traceparent

pytestmark = pytest.mark.integration

WORKER = Path(__file__).with_name("t09_worker.py")
TIMEOUT = 60


def start(*arguments: str) -> "subprocess.Popen[str]":
    """Start the worker in the test's own folder."""
    return subprocess.Popen(
        [sys.executable, str(WORKER), *arguments],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def run_together(*processes: "subprocess.Popen[str]") -> list[str]:
    """Let processes that are ready start at the same moment, and give what they print."""
    printed = []
    try:
        for process in processes:
            assert process.stdout is not None
            line = process.stdout.readline()
            assert line == "ready\n", process.communicate(timeout=TIMEOUT)[1]
        for process in processes:
            assert process.stdin is not None
            process.stdin.write("go\n")
            process.stdin.flush()
        for process in processes:
            out, errors = process.communicate(timeout=TIMEOUT)
            assert process.returncode == 0, errors
            printed.append(out)
    finally:
        for process in processes:
            process.kill()
            process.wait()
    return printed


def test_two_processes_store_every_span() -> None:
    count = 200
    # Neither finds a store: both create it, and the pseudonym key, at the same time.
    first, second = run_together(
        start("write", "first", str(count)), start("write", "second", str(count))
    )
    assert first == second
    assert first.startswith("user:")
    engine = open_store(make_settings().telemetry_db_path)
    spans = exported_spans(engine)
    assert set(spans) == {f"{name}-{n}" for name in ("first", "second") for n in range(count)}
    assert all(span.events[0].name == "half way" for span in spans.values())
    assert row_count(engine, "outbox") == 2 * count
    status = read_status(engine)
    assert (status.spans, status.span_states["pending"], status.failed_writes) == (
        2 * count,
        2 * count,
        0,
    )
    engine.dispose()


def test_two_senders_never_take_the_same_span(telemetry: Telemetry, tmp_path: Path) -> None:
    ids = [emit(f"span-{number}", text="x" * 300) for number in range(120)]
    logs = [tmp_path / "first.txt", tmp_path / "second.txt"]
    run_together(*(start("send", str(log)) for log in logs))
    sent = [line for log in logs for line in log.read_text().splitlines()]
    assert sorted(sent) == sorted(ids)
    assert read_status(telemetry.engine).span_states["sent"] == 120


def test_a_worker_killed_while_sending(
    app: sa.Engine, telemetry: Telemetry, langfuse: FakeLangfuse, clock: Clock
) -> None:
    add_case(app)
    process = start("die")
    out, errors = process.communicate(timeout=TIMEOUT)
    assert process.returncode == EXIT_CODE, errors
    assert span_states(telemetry.engine) == {"investigate": "sending"}
    with store.write_session(app) as session:
        saved = save_traceparent(session, run_id=RUN, case_id=CASE)
    assert saved == out.strip()
    with tracing.span("post", {"run_id": RUN, "case_id": CASE}, parent=saved):
        pass
    restarted = make_sender(telemetry, langfuse, clock)
    restarted.recover()
    assert restarted.send_due() == 1
    assert span_states(telemetry.engine) == {"investigate": "uncertain", "post": "sent"}
    first, second = read_spans(telemetry.engine, run_id=RUN, case_id=CASE)
    assert first.trace_id == second.trace_id
    assert second.parent_span_id == first.span_id


def test_the_spans_of_dbos_are_stored_and_queued(telemetry: Telemetry) -> None:
    process = start("dbos")
    _, errors = process.communicate(timeout=TIMEOUT)
    assert process.returncode == 0, errors
    found = {
        span.name: (span.scope, span.state)
        for span in read_spans(telemetry.engine, run_id=RUN, case_id=CASE)
    }
    assert ("ours", ("recon", "pending")) in found.items()
    dbos = [name for name, (scope, _) in found.items() if scope == "dbos-tracer"]
    assert len(dbos) == 2
    assert {found[name][1] for name in dbos} == {"pending"}
    assert attributes_of(exported_spans(telemetry.engine)["theirs"]) == {"x": 1}
    assert read_status(telemetry.engine).span_states["pending"] == 3
