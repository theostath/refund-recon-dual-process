"""The span interface, with tracing on and off."""

from collections.abc import Iterator

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode

from recon import tracing

CALLER = "00-11111111111111111111111111111111-2222222222222222-01"
UNSAMPLED = "00-11111111111111111111111111111111-2222222222222222-00"
CALLER_TRACE = int("1" * 32, 16)


@pytest.fixture
def spans() -> Iterator[InMemorySpanExporter]:
    """Tracing switched on, with finished spans kept in memory."""
    exporter = InMemorySpanExporter()
    tracing.enable(SimpleSpanProcessor(exporter))
    yield exporter
    tracing.disable()


def by_name(exporter: InMemorySpanExporter) -> dict[str, ReadableSpan]:
    """Finished spans by name."""
    return {span.name: span for span in exporter.get_finished_spans()}


def ids(span: ReadableSpan) -> tuple[int, int]:
    """Trace and span ID."""
    assert span.context is not None
    return span.context.trace_id, span.context.span_id


def test_switched_off_spans_do_nothing() -> None:
    tracing.disable()
    with tracing.span("work", {"case_id": "case-1"}, parent=CALLER) as span:
        span.set_attribute("later", 1)
        assert not span.is_recording()
        assert tracing.current_traceparent() is None
    with pytest.raises(ValueError, match="boom"), tracing.span("work"):
        raise ValueError("boom")


def test_disable_stops_recording(spans: InMemorySpanExporter) -> None:
    with tracing.span("before"):
        pass
    tracing.disable()
    with tracing.span("after"):
        pass
    assert set(by_name(spans)) == {"before"}


def test_attributes_and_nesting(spans: InMemorySpanExporter) -> None:
    with tracing.span("outer", {"case_id": "case-1", "turn": 2}), tracing.span("inner") as inner:
        inner.set_attribute("system", "s2")
    found = by_name(spans)
    assert dict(found["outer"].attributes or {}) == {"case_id": "case-1", "turn": 2}
    assert dict(found["inner"].attributes or {}) == {"system": "s2"}
    assert found["outer"].parent is None
    assert found["inner"].parent is not None
    assert (found["inner"].parent.trace_id, found["inner"].parent.span_id) == ids(found["outer"])


def test_a_saved_trace_continues_under_a_new_provider(spans: InMemorySpanExporter) -> None:
    """The decision and posting join the case's trace, also after a restart."""
    assert tracing.current_traceparent() is None
    with tracing.span("case"):
        saved = tracing.current_traceparent()
    assert saved is not None
    later = InMemorySpanExporter()
    tracing.enable(SimpleSpanProcessor(later))
    with tracing.span("posting", parent=saved):
        pass
    case, posting = by_name(spans)["case"], by_name(later)["posting"]
    assert "posting" not in by_name(spans)
    assert posting.parent is not None
    assert (posting.parent.trace_id, posting.parent.span_id) == ids(case)
    assert ids(posting)[0] == ids(case)[0]


def test_an_unsampled_parent_cannot_hide_a_span(spans: InMemorySpanExporter) -> None:
    with tracing.span("work", parent=UNSAMPLED):
        pass
    assert ids(by_name(spans)["work"])[0] == CALLER_TRACE


def test_the_environment_cannot_switch_sampling_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OTEL_TRACES_SAMPLER", "always_off")
    exporter = InMemorySpanExporter()
    tracing.enable(SimpleSpanProcessor(exporter))
    with tracing.span("work"):
        pass
    tracing.disable()
    assert set(by_name(exporter)) == {"work"}


@pytest.mark.parametrize("caller", [CALLER, UNSAMPLED])
def test_a_link_starts_a_new_root(spans: InMemorySpanExporter, caller: str) -> None:
    with tracing.span("library"), tracing.span("request", link=caller):
        pass
    request = by_name(spans)["request"]
    assert request.parent is None
    assert ids(request)[0] not in {CALLER_TRACE, ids(by_name(spans)["library"])[0]}
    assert [link.context.trace_id for link in request.links] == [CALLER_TRACE]


@pytest.mark.parametrize("bad", ["", "nonsense", "00-0-0-01", CALLER[:-3]])
def test_a_malformed_trace_is_ignored(spans: InMemorySpanExporter, bad: str) -> None:
    with tracing.span("child", parent=bad):
        pass
    with tracing.span("linked", link=bad):
        pass
    found = by_name(spans)
    assert found["child"].parent is None
    assert found["linked"].parent is None
    assert not found["linked"].links


def test_an_exception_marks_the_span_and_passes(spans: InMemorySpanExporter) -> None:
    error = ValueError("boom")
    with pytest.raises(ValueError, match="boom") as caught, tracing.span("work"):
        raise error
    assert caught.value is error
    assert by_name(spans)["work"].status.status_code is StatusCode.ERROR


def test_enable_leaves_the_global_provider_alone() -> None:
    """Libraries create spans on the global provider (F-22)."""
    before = trace.get_tracer_provider()
    provider = tracing.enable()
    try:
        assert trace.get_tracer_provider() is before
        assert provider is not before
    finally:
        tracing.disable()
