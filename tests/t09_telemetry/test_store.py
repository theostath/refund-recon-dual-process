"""Every span is stored whole with its outbox row, and nothing breaks when that fails (AC-11)."""

import json
import logging
import sqlite3
import threading
from collections.abc import Iterator

import pytest
import sqlalchemy as sa
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.common.trace_encoder import encode_spans
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanKind, Status, StatusCode
from t09_support import (
    CASE,
    RUN,
    STATES,
    Clock,
    emit,
    exported,
    exported_spans,
    make_settings,
    row_count,
    span_states,
)

from recon import tracing
from recon.telemetry import (
    Telemetry,
    export_spans,
    open_store,
    read_spans,
    read_status,
    start_telemetry,
)

CALLER = "00-11111111111111111111111111111111-2222222222222222-01"


@pytest.fixture
def original(telemetry: Telemetry) -> InMemorySpanExporter:
    """The finished spans as OpenTelemetry holds them."""
    exporter = InMemorySpanExporter()
    telemetry.provider.add_span_processor(SimpleSpanProcessor(exporter))
    return exporter


def abort_inserts(telemetry: Telemetry, table: str) -> None:
    """Make every insert into a table fail."""
    with telemetry.engine.begin() as connection:
        connection.execute(
            sa.text(
                f"CREATE TRIGGER broken BEFORE INSERT ON {table} "
                "BEGIN SELECT RAISE(ABORT, 'no'); END"
            )
        )


def repair(telemetry: Telemetry) -> None:
    with telemetry.engine.begin() as connection:
        connection.execute(sa.text("DROP TRIGGER broken"))


# Whole


def test_a_span_is_exported_exactly_as_opentelemetry_encodes_it(
    telemetry: Telemetry, original: InMemorySpanExporter
) -> None:
    tracer = telemetry.provider.get_tracer("recon", "1.2", "https://example.org/schema")
    link = trace.Link(
        trace.SpanContext(int("3" * 32, 16), int("4" * 16, 16), is_remote=True), {"why": "caller"}
    )
    with tracer.start_as_current_span(
        "whole", kind=SpanKind.CLIENT, links=[link], start_time=1_780_315_200_123_456_789
    ) as span:
        span.set_attributes(
            {
                "text": "Επιστροφή €40",
                "big": 2**62,
                "share": 0.1,
                "yes": True,
                "list": ["a", "b"],
                "numbers": [1, 2],
                "empty": "",
            }
        )
        span.add_event("half way", {"n": 1}, timestamp=1_780_315_200_200_000_001)
        # Never raised, so that its stack trace holds no path that would be changed.
        span.record_exception(ValueError("βλάβη"))
        span.set_status(Status(StatusCode.ERROR, "βλάβη"))
    (stored,) = exported(telemetry.engine)
    assert stored == encode_spans(original.get_finished_spans())
    (proto,) = stored.resource_spans[0].scope_spans[0].spans
    assert [event.name for event in proto.events] == ["half way", "exception"]
    assert proto.links[0].span_id.hex() == "4" * 16
    assert proto.status.code == StatusCode.ERROR.value
    assert stored.resource_spans[0].resource.attributes


def test_a_child_keeps_its_parent_and_an_outside_root_its_link(
    telemetry: Telemetry, original: InMemorySpanExporter
) -> None:
    with tracing.span("request", link=CALLER), tracing.span("child") as child:
        child.set_status(Status(StatusCode.OK))
    messages = exported(telemetry.engine)
    assert messages == [encode_spans([span]) for span in original.get_finished_spans()]
    spans = exported_spans(telemetry.engine)
    assert spans["child"].parent_span_id == spans["request"].span_id
    assert spans["request"].parent_span_id == b""
    assert spans["request"].links[0].trace_id.hex() == "1" * 32
    assert spans["request"].trace_id.hex() != "1" * 32


def test_export_has_one_line_for_each_span_in_the_order_stored(telemetry: Telemetry) -> None:
    for name in ("first\nline", "second", "third\u2028x"):
        emit(name)
    lines: list[str] = []

    class Out:
        def write(self, text: str) -> int:
            lines.append(text)
            return len(text)

    assert export_spans(telemetry.engine, Out()) == 3  # type: ignore[arg-type]
    text = "".join(lines)
    assert text.count("\n") == 3
    names = [
        json.loads(line)["resourceSpans"][0]["scopeSpans"][0]["spans"][0]["name"]
        for line in text.split("\n")[:-1]
    ]
    assert names == ["first\nline", "second", "third\u2028x"]


# The store


def test_the_store_has_its_own_file_with_wal_and_a_busy_timeout(telemetry: Telemetry) -> None:
    settings = make_settings()
    assert telemetry.engine.url.database == str(settings.telemetry_db_path)
    assert not settings.app_db_path.exists()
    with telemetry.engine.connect() as connection:
        assert connection.execute(sa.text("PRAGMA journal_mode")).scalar_one() == "wal"
        assert connection.execute(sa.text("PRAGMA busy_timeout")).scalar_one() == 30_000


def test_opening_the_store_again_keeps_what_is_there(telemetry: Telemetry) -> None:
    emit("before")
    telemetry.close()
    again = open_store(make_settings().telemetry_db_path)
    assert span_states(again) == {"before": "pending"}
    again.dispose()


def test_a_write_waits_for_another_writer(telemetry: Telemetry) -> None:
    other = sqlite3.connect(str(telemetry.engine.url.database), check_same_thread=False)
    other.execute("BEGIN IMMEDIATE")
    timer = threading.Timer(0.3, other.rollback)
    timer.start()
    emit("patient")
    timer.join()
    other.close()
    assert telemetry.failed_writes == 0
    assert span_states(telemetry.engine) == {"patient": "pending"}


# The outbox row


def test_only_our_spans_and_those_of_dbos_are_queued(telemetry: Telemetry) -> None:
    for scope in ("recon", "dbos-tracer", "fastapi", "mcp", "recon.other", "opentelemetry"):
        with telemetry.provider.get_tracer(scope).start_as_current_span(
            f"by {scope}", attributes={"run_id": RUN}
        ):
            pass
    assert set(exported_spans(telemetry.engine)) == {
        "by recon",
        "by dbos-tracer",
        "by fastapi",
        "by mcp",
        "by recon.other",
        "by opentelemetry",
    }
    status = read_status(telemetry.engine)
    assert status.spans == 6
    assert status.span_states == dict.fromkeys(STATES, 0) | {"pending": 2}
    assert row_count(telemetry.engine, "spans") == 6
    assert row_count(telemetry.engine, "outbox") == 2


def test_replay_stores_everything_and_queues_nothing(clock: Clock) -> None:
    telemetry = start_telemetry(make_settings(model_mode="replay"), clock=clock)
    emit("replayed")
    telemetry.record_score(trace_id="a" * 32, name="escalated", value=True)
    assert span_states(telemetry.engine) == {"replayed": None}
    status = read_status(telemetry.engine)
    assert status.spans == 1
    assert status.span_states == status.score_states == dict.fromkeys(STATES, 0)
    telemetry.close()


@pytest.mark.parametrize("table", ["spans", "outbox"])
def test_a_span_and_its_outbox_row_are_stored_together_or_not_at_all(
    telemetry: Telemetry, table: str
) -> None:
    abort_inserts(telemetry, table)
    emit("lost")
    assert row_count(telemetry.engine, "spans") == 0
    assert row_count(telemetry.engine, "outbox") == 0
    assert telemetry.failed_writes == 1


# Failed writes


def test_a_failed_write_does_not_touch_the_work(
    telemetry: Telemetry, caplog: pytest.LogCaptureFixture
) -> None:
    abort_inserts(telemetry, "spans")
    with caplog.at_level(logging.DEBUG):
        with tracing.span("work", {"note": "private-note-551"}):
            done = True
        with pytest.raises(KeyError, match="its own"), tracing.span("work"):
            raise KeyError("its own")
    assert done
    assert telemetry.failed_writes == 2
    assert any(record.levelno >= logging.WARNING for record in caplog.records)
    assert "private-note-551" not in caplog.text


def test_failed_writes_are_shown_once_the_store_works_again(telemetry: Telemetry) -> None:
    abort_inserts(telemetry, "spans")
    emit("lost")
    emit("lost too")
    repair(telemetry)
    assert read_status(telemetry.engine).failed_writes == 0
    emit("kept")
    emit("kept too")
    assert read_status(telemetry.engine).failed_writes == 2
    telemetry.close()
    # Another process adds its own to the same figure.
    second = start_telemetry(make_settings())
    abort_inserts(second, "outbox")
    emit("lost")
    repair(second)
    emit("kept")
    assert second.failed_writes == 1
    assert read_status(second.engine).failed_writes == 3
    second.close()


# Reading


@pytest.fixture
def ended(telemetry: Telemetry) -> Iterator[list[ReadableSpan]]:
    """Spans of two cases and two runs, some of them starting in the same clock tick."""
    ours = telemetry.provider.get_tracer("recon")
    theirs = telemetry.provider.get_tracer("dbos-tracer")
    case = {"run_id": RUN, "case_id": CASE}

    def one(
        tracer: trace.Tracer,
        name: str,
        start: int,
        parent: trace.Span | None = None,
        **attributes: str,
    ) -> trace.Span:
        context = trace.set_span_in_context(parent) if parent else None
        return tracer.start_span(name, context, attributes=attributes, start_time=start)

    root = one(ours, "root", 100, **case)
    child = one(ours, "child", 100, root, **case)
    grandchild = one(ours, "grandchild", 100, child, **case)
    decide = one(ours, "decide", 300, root, workflow_id="decision:item-1", **case)
    spans = [
        grandchild,
        child,
        root,
        one(theirs, "workflow", 90, operationUUID=f"case:{RUN}:{CASE}"),
        one(theirs, "decision workflow", 290, operationUUID="decision:item-1"),
        decide,
        one(theirs, "someone else's", 5, operationUUID="decision:item-2"),
        one(ours, "other case", 200, run_id=RUN, case_id="case-10"),
        one(theirs, "other workflow", 210, operationUUID=f"case:{RUN}:case-10"),
        one(ours, "other run", 1, run_id="runX1", case_id=CASE),
        one(theirs, "other run's workflow", 2, operationUUID=f"case:runX1:{CASE}"),
    ]
    for span in spans:
        span.end(end_time=400)
    yield [span for span in spans if isinstance(span, ReadableSpan)]


@pytest.mark.usefixtures("ended")
def test_the_spans_of_a_case_come_in_order_with_those_of_dbos(telemetry: Telemetry) -> None:
    found = read_spans(telemetry.engine, run_id=RUN, case_id=CASE)
    names = [span.name for span in found]
    assert names == ["workflow", "root", "child", "grandchild", "decision workflow", "decide"]
    root, child = found[1], found[2]
    assert (root.parent_span_id, child.parent_span_id) == (None, root.span_id)
    assert root.trace_id == child.trace_id
    assert (root.start_ns, root.end_ns, root.scope) == (100, 400, "recon")
    assert root.attributes["case_id"] == CASE
    assert found[0].scope == "dbos-tracer"
    assert found[0].state == "pending"


@pytest.mark.usefixtures("ended")
def test_the_spans_of_a_run_cover_all_its_cases_and_no_other_run(telemetry: Telemetry) -> None:
    names = {span.name for span in read_spans(telemetry.engine, run_id=RUN)}
    assert names == {
        "workflow",
        "root",
        "child",
        "grandchild",
        "decision workflow",
        "decide",
        "other case",
        "other workflow",
    }
    assert read_spans(telemetry.engine, run_id="run-unknown") == []


def test_a_run_id_is_not_a_pattern(telemetry: Telemetry) -> None:
    theirs = telemetry.provider.get_tracer("dbos-tracer")
    for run_id in ("run_1", "runx1", "run%"):
        theirs.start_span(run_id, attributes={"operationUUID": f"case:{run_id}:c"}).end()
    assert [span.name for span in read_spans(telemetry.engine, run_id="run_1")] == ["run_1"]
    assert [span.name for span in read_spans(telemetry.engine, run_id="run%")] == ["run%"]
