"""What no answer, span or log may have, and whose trace a request is in (AC-42, F-22).

Every answer of every test is searched for the marker, the person, placeholders, keys, tokens and
paths. The flow with a real System 2 is in `test_socket.py`.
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
from t13_support import rpc
from t14_cases import PERSON
from t14_support import INTERNAL, NOWHERE, World, message

from recon import store
from recon.service import Service


def outside(world: World) -> list[Span]:
    """The spans of requests from outside, oldest first."""
    return [span for span in world.spans() if span.name == "outside.request"]


def attributes(span: Span) -> dict[str, str]:
    """The text attributes of a span."""
    return {pair.key: pair.value.string_value for pair in span.attributes}


def test_the_marker_is_everywhere_but_in_an_answer(world: World) -> None:
    agent = world.agent()
    task = agent.start("n1", "key-1")
    world.review(task.id, ("suspected_instruction",), f"broken by {MARKER} in {world.folder}")
    (case,) = world.rows(store.cases)
    assert MARKER in case["error"]
    assert MARKER in case["proposal"]["explanation"]
    assert "PERSON_1" in case["proposal"]["explanation"]
    assert world.rows(store.reductions)[0]["names"] == {"PERSON_1": PERSON}
    assert PERSON in world.shared.cases["case-n1"].model_dump_json()

    waiting = agent.get(task.id)
    assert waiting.data is not None
    assert waiting.data["reasons"] == ["suspected_instruction"]
    agent.start("n1", "key-1", at_once=False)
    agent.start(taskId=task.id, parts=[{"text": "what do the notes say?"}])
    agent.ask("ListTasks", {"includeArtifacts": True, "historyLength": 10})
    agent.fail("SendMessage", message("n2", "key-1"))
    world.set_state(task.id, "closed_rejected")
    assert agent.get(task.id).result["state"] == "closed_rejected"
    agent.ask("ListTasks", {"includeArtifacts": True})
    agent.fail("CancelTask", {"id": task.id})


@pytest.mark.parametrize(
    ("method", "params", "name"),
    [
        ("SendMessage", message("n1"), "start_investigation"),
        ("SendStreamingMessage", message("n1"), "start_investigation"),
        ("GetTask", {"id": NOWHERE}, "get_investigation"),
        ("CancelTask", {"id": NOWHERE}, "cancel_investigation"),
    ],
)
def test_an_unexpected_error_says_nothing(
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    method: str,
    params: dict[str, object],
    name: str,
) -> None:
    """The SDK by itself would send its text to the client, and log it."""
    caplog.set_level(logging.DEBUG)
    agent = world.agent()

    def fail(_self: Service, **_arguments: object) -> None:
        raise RuntimeError(f"broken by {MARKER} in {world.folder} with {agent.token}")

    monkeypatch.setattr(Service, name, fail)
    found = agent.fail(method, params)
    assert (found.number, found.code) == (INTERNAL, "internal")
    assert "broken" not in found.message
    assert "RuntimeError" not in found.message
    assert "RuntimeError" in caplog.text  # its kind and place help whoever runs this
    assert "broken" not in caplog.text


def test_the_token_is_in_no_log_and_no_span(world: World, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    agent = world.agent()
    task = agent.start("n1")
    agent.get(task.id)
    agent.ask("ListTasks", {})
    agent.ask("CancelTask", {"id": task.id})
    agent.fail("SubscribeToTask", {"id": task.id})
    agent.send(b"{")
    assert str(agent.token) not in caplog.text
    spans = "".join(map(str, world.spans()))
    assert outside(world)
    assert str(agent.token) not in spans
    assert agent.client_id not in spans


def test_what_a_client_sent_is_in_no_log(world: World, caplog: pytest.LogCaptureFixture) -> None:
    """The SDK logs whole requests, and errors that repeat a part of them."""
    caplog.set_level(logging.DEBUG)
    agent = world.agent()
    secret = "MY-OWN-SECRET"
    agent.start("n1", metadata={"note": secret})
    agent.fail("SendMessage", message("n2", role=secret))
    agent.fail("SendMessage", {"message": secret})
    agent.fail("GetTask", {"id": {secret: secret}})
    agent.fail(secret, {})
    agent.send({"jsonrpc": secret, "id": secret, "method": secret})
    assert secret not in caplog.text


@pytest.mark.parametrize("flags", ["01", "00"])
def test_a_callers_trace_is_only_a_link(world: World, flags: str) -> None:
    """AC-42: it neither becomes our parent nor switches our spans off."""
    trace_id, span_id = secrets.token_hex(16), secrets.token_hex(8)
    agent = world.agent()
    params = message("n1", metadata={"traceparent": f"00-{'c' * 32}-{'d' * 16}-{flags}"})
    headers = {
        "traceparent": f"00-{trace_id}-{span_id}-{flags}",
        "tracestate": "vendor=1",
        "baggage": "a=b",
    }
    agent.ask("SendMessage", params, **headers)
    (request,) = outside(world)
    assert request.parent_span_id == b""
    assert attributes(request)["interface"] == "a2a"
    assert [(link.trace_id.hex(), link.span_id.hex()) for link in request.links] == [
        (trace_id, span_id)
    ]
    spans = world.spans()
    assert "case.start" in [span.name for span in spans]
    assert not {span.trace_id.hex() for span in spans} & {trace_id, "c" * 32}
    (case,) = world.rows(store.cases)
    assert case["traceparent"].split("-")[1] not in (trace_id, "c" * 32)
    assert int(case["traceparent"].split("-")[3], 16) & 1, "our trace is not sampled"


def test_the_sdk_leaves_no_spans(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """F-22."""
    seen = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(seen))
    monkeypatch.setattr(trace, "get_tracer_provider", lambda: provider)
    agent = world.agent()
    task = agent.start("n1")
    agent.get(task.id)
    agent.send(rpc("SubscribeToTask", {"id": NOWHERE}))
    with trace.get_tracer("the test itself").start_as_current_span("one"):
        pass
    assert [span.name for span in seen.get_finished_spans()] == ["one"]
