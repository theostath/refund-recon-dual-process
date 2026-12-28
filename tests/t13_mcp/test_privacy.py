"""What no answer, span or log may have, and whose trace a request is in (AC-42, F-22).

`check_answer` looks for the marker, keys, tokens and paths in every answer of every test.
"""

import logging
import secrets

import pytest
from opentelemetry import trace
from opentelemetry.proto.trace.v1.trace_pb2 import Span
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from t13_cases import MARKER
from t13_support import TOOLS, World, calling, rpc

from recon import store
from recon.service import Service


def attributes(span: Span) -> dict[str, str]:
    """The text attributes of a span."""
    return {pair.key: pair.value.string_value for pair in span.attributes}


def outside(world: World) -> list[Span]:
    """The spans of requests from outside, oldest first."""
    return [span for span in world.spans() if span.name == "outside.request"]


# Text


def test_the_marker_is_everywhere_but_in_an_answer(world: World) -> None:
    """The flow with a real System 2 is in `test_socket.py`; this one has a saved error too."""
    agent = world.agent()
    handle = agent.start("n1").value["handle"]
    world.review(handle, ("suspected_instruction",), f"broken by {MARKER} in {world.folder}")
    assert MARKER in world.rows(store.cases)[0]["error"]
    assert MARKER in world.shared.cases["case-n1"].model_dump_json()
    found = agent.call("get_investigation", handle=handle).value
    assert found["reasons"] == ["suspected_instruction"]
    for tool, arguments in (
        ("list_cases", {}),
        ("get_case", {"case_id": "case-n1"}),
        ("start_investigation", {"case_id": "case-n1", "request_id": "again"}),
        ("get_report", {}),
        ("cancel_investigation", {"handle": handle}),
        ("cancel_investigation", {"handle": handle}),  # now a conflict
        ("get_investigation", {"handle": handle}),
    ):
        agent.call(tool, **arguments)


@pytest.mark.parametrize(
    ("tool", "method"),
    [
        ("start_investigation", "start_investigation"),
        ("get_investigation", "get_investigation"),
        ("cancel_investigation", "cancel_investigation"),
    ],
)
def test_an_unexpected_error_says_nothing(
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    tool: str,
    method: str,
) -> None:
    caplog.set_level(logging.DEBUG)
    agent = world.agent()
    text = f"broken by {MARKER} in {world.folder} with {agent.token}"

    def fail(_self: Service, **_arguments: object) -> None:
        raise RuntimeError(text)

    monkeypatch.setattr(Service, method, fail)
    found = agent.harmless(tool).error
    assert found["code"] == "internal"
    assert "broken" not in found["message"]
    assert "RuntimeError" not in found["message"]
    assert "RuntimeError" in caplog.text  # its kind and place help whoever runs this
    assert "broken" not in caplog.text


def test_a_gate_that_fails_says_nothing(
    world: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Like every other answer it has no length, or the official client would hang (F-21)."""
    caplog.set_level(logging.DEBUG)
    agent = world.agent()

    def fail(*_arguments: object, **_named: object) -> None:
        raise RuntimeError(f"broken by {MARKER} in {world.folder} with {agent.token}")

    monkeypatch.setattr(store, "read_session", fail)
    answer = agent.send()
    assert answer.status_code == 500
    assert "content-length" not in answer.headers
    found = answer.json()
    assert (found["jsonrpc"], found["id"]) == ("2.0", None)
    assert found["error"]["data"] == {"code": "internal"}
    assert "broken" not in answer.text
    assert "RuntimeError" in caplog.text
    assert "broken" not in caplog.text


def test_the_token_is_in_no_log_and_no_span(world: World, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    agent = world.agent()
    token = str(agent.token)
    for tool in TOOLS:
        agent.harmless(tool)
    agent.send(headers={"Authorization": f"Basic {token}"})
    agent.send(b"{")
    assert token not in caplog.text
    spans = world.spans()
    assert outside(world)
    assert token not in "".join(map(str, spans))
    # Clients have pseudonyms there.
    assert agent.client_id not in "".join(map(str, spans))


# Traces


def test_a_request_has_one_root_span_of_ours(world: World) -> None:
    first, second = world.agent(), world.agent()
    for agent in (first, first, second):
        agent.call("list_cases")
    found = outside(world)
    assert len(found) == 3
    assert len({span.trace_id for span in found}) == 3
    for span in found:
        assert span.parent_span_id == b""
        assert list(span.links) == []
        assert attributes(span)["interface"] == "mcp"
    who = [attributes(span)["client_id"] for span in found]
    assert who[0] == who[1] != who[2]


def test_refused_requests_leave_no_span(world: World) -> None:
    agent = world.agent()
    agent.send(headers={"Authorization": "Bearer x"})
    for _ in range(31):
        agent.send()
    assert len(outside(world)) == 30


@pytest.mark.parametrize("flags", ["01", "00"])
def test_a_callers_trace_is_only_a_link(world: World, flags: str) -> None:
    """AC-42: it neither becomes our parent nor switches our spans off."""
    trace_id, span_id = secrets.token_hex(16), secrets.token_hex(8)
    hostile = f"00-{trace_id}-{span_id}-{flags}"
    agent = world.agent()
    message = calling("start_investigation", case_id="case-n1", request_id="r")
    message["params"]["_meta"] = {"traceparent": f"00-{'c' * 32}-{'d' * 16}-{flags}"}
    found = agent.ask(message, traceparent=hostile, tracestate="vendor=1", baggage="a=b")
    handle = found["result"]["structuredContent"]["handle"]

    (request,) = outside(world)
    assert request.parent_span_id == b""
    assert [(link.trace_id.hex(), link.span_id.hex()) for link in request.links] == [
        (trace_id, span_id)
    ]
    spans = world.spans()
    assert "case.start" in [span.name for span in spans]
    assert not {span.trace_id.hex() for span in spans} & {trace_id, "c" * 32}
    saved = world.rows(store.cases, run_id=handle)[0]["traceparent"]
    assert saved.split("-")[1] not in (trace_id, "c" * 32)
    assert int(saved.split("-")[3], 16) & 1, "our trace is not sampled"


@pytest.mark.parametrize("header", ["", "nonsense", f"00-{'0' * 32}-{'0' * 16}-01", "x" * 5_000])
def test_a_broken_trace_header_changes_nothing(world: World, header: str) -> None:
    assert world.agent().send(headers={"traceparent": header}).status_code == 200
    (request,) = outside(world)
    assert (request.parent_span_id, list(request.links)) == (b"", [])


def test_the_sdk_leaves_no_spans(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """F-22: neither on the global provider, nor with the caller's trace as the parent."""
    seen = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(seen))
    monkeypatch.setattr(trace, "get_tracer_provider", lambda: provider)
    monkeypatch.setattr("mcp.shared._otel._tracer", provider.get_tracer("mcp-python-sdk"))
    agent = world.agent()
    message = calling("list_cases")
    message["params"]["_meta"] = {"traceparent": f"00-{'a' * 32}-{'b' * 16}-01"}
    agent.ask(message)
    agent.ask(rpc("tools/list"))
    with provider.get_tracer("the test itself").start_as_current_span("one"):
        pass
    assert [span.name for span in seen.get_finished_spans()] == ["one"]
