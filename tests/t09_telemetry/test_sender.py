"""The outbox: each state, what leads to it, and what is on the wire."""

import logging
import os
import ssl
import traceback
from collections.abc import Callable
from typing import Any

import httpx2
import pytest
import truststore
from pydantic import SecretStr
from t09_support import (
    BASE_URL,
    BASIC,
    PUBLIC_KEY,
    RUN,
    SECRET_KEY,
    Answer,
    Clock,
    FakeLangfuse,
    Stored,
    body_of,
    emit,
    exported,
    files_of,
    make_sender,
    make_settings,
    otlp_answer,
    parse_otlp_json,
    score_counts,
    span_states,
    spans_in,
)

from recon import outbox
from recon.outbox import Sender, delivery
from recon.telemetry import Telemetry, read_status, start_telemetry

TRACE = "a" * 32


def refused() -> httpx2.ConnectError:
    return httpx2.ConnectError("connection refused")


def status(code: int, **headers: str) -> httpx2.Response:
    """An answer without a useful body."""
    return httpx2.Response(code, json={"message": "no"}, headers=headers)


# Accepted


@pytest.mark.parametrize("protobuf", [False, True])
def test_accepted_spans_are_sent_once(
    telemetry: Telemetry, langfuse: FakeLangfuse, sender: Sender, protobuf: bool
) -> None:
    langfuse.protobuf_answers = protobuf
    ids = {emit("a"), emit("b")}
    assert sender.send_due() == 2
    assert span_states(telemetry.engine) == {"a": "sent", "b": "sent"}
    assert [set(batch) for batch in langfuse.batches] == [ids]
    assert sender.send_due() == 0
    assert len(langfuse.requests) == 1
    assert len(exported(telemetry.engine)) == 2


@pytest.mark.parametrize(
    "answer",
    [
        httpx2.Response(200, content=b""),
        otlp_answer(0, "a warning"),
        otlp_answer(0, "a warning", protobuf=True),
    ],
)
def test_an_empty_answer_or_a_warning_is_a_success(
    telemetry: Telemetry, langfuse: FakeLangfuse, sender: Sender, answer: httpx2.Response
) -> None:
    langfuse.answers = [answer]
    emit("a")
    assert sender.send_due() == 1
    assert span_states(telemetry.engine) == {"a": "sent"}


def test_what_is_sent_is_what_is_stored(
    telemetry: Telemetry, langfuse: FakeLangfuse, sender: Sender
) -> None:
    emit("a", note="Επιστροφή")
    with telemetry.provider.get_tracer("some.library").start_as_current_span("not ours"):
        pass
    with telemetry.provider.get_tracer("dbos-tracer").start_as_current_span("workflow"):
        pass
    sender.send_due()
    stored = [one for one in exported(telemetry.engine) if spans_in(one)[0].name != "not ours"]
    (request,) = langfuse.requests
    body = body_of(request)
    if request.headers["content-type"].startswith("application/json"):
        sent = parse_otlp_json(body)
    else:
        sent = type(stored[0]).FromString(body)
    found = {
        span.name: (scope.scope.name, resource.resource, span)
        for resource in sent.resource_spans
        for scope in resource.scope_spans
        for span in scope.spans
    }
    assert found == {
        one.resource_spans[0].scope_spans[0].spans[0].name: (
            one.resource_spans[0].scope_spans[0].scope.name,
            one.resource_spans[0].resource,
            one.resource_spans[0].scope_spans[0].spans[0],
        )
        for one in stored
    }
    assert set(found) == {"a", "workflow"}


# Not accepted

NOT_SENT: list[tuple[str, Callable[[], Answer], str, str]] = [
    ("refused", refused, "pending", "pending"),
    ("connect timeout", lambda: httpx2.ConnectTimeout("slow"), "pending", "pending"),
    ("401", lambda: status(401), "pending", "pending"),
    ("429", lambda: status(429), "pending", "pending"),
    ("read timeout", lambda: httpx2.ReadTimeout("slow"), "uncertain", "pending"),
    ("write timeout", lambda: httpx2.WriteTimeout("slow"), "uncertain", "pending"),
    ("lost", lambda: httpx2.ReadError("reset"), "uncertain", "pending"),
    ("cut off", lambda: httpx2.RemoteProtocolError("closed"), "uncertain", "pending"),
    ("unexpected", lambda: RuntimeError("a bug"), "uncertain", "pending"),
    ("500", lambda: status(500), "uncertain", "pending"),
    ("503", lambda: status(503), "uncertain", "pending"),
    ("400", lambda: status(400), "failed", "failed"),
    ("403", lambda: status(403), "failed", "failed"),
    ("404", lambda: status(404), "failed", "failed"),
    ("408", lambda: status(408), "failed", "failed"),
    ("413", lambda: status(413), "failed", "failed"),
    ("302", lambda: status(302, location=f"{BASE_URL}/elsewhere"), "failed", "failed"),
    ("all rejected", lambda: otlp_answer(2, "bad"), "failed", ""),
    ("all rejected, protobuf", lambda: otlp_answer(2, "bad", protobuf=True), "failed", ""),
    ("some rejected", lambda: otlp_answer(1, "bad"), "uncertain", ""),
    ("some rejected, protobuf", lambda: otlp_answer(1, "bad", protobuf=True), "uncertain", ""),
    ("not Langfuse", lambda: httpx2.Response(200, html="<p>Sign in</p>"), "uncertain", ""),
]


@pytest.mark.parametrize(
    ("answer", "state"), [(one[1], one[2]) for one in NOT_SENT], ids=[one[0] for one in NOT_SENT]
)
def test_the_state_of_spans_after_each_answer(
    telemetry: Telemetry,
    langfuse: FakeLangfuse,
    sender: Sender,
    clock: Clock,
    answer: Callable[[], Answer],
    state: str,
) -> None:
    langfuse.answers = [answer()]
    emit("a")
    emit("b")
    assert sender.send_due() == 0
    assert span_states(telemetry.engine) == {"a": state, "b": state}
    assert read_status(telemetry.engine).last_error
    clock.now += 100_000
    assert sender.send_due() == (2 if state == "pending" else 0)
    after = "sent" if state == "pending" else state
    assert span_states(telemetry.engine) == {"a": after, "b": after}
    assert len(langfuse.requests) == (2 if state == "pending" else 1)


@pytest.mark.parametrize(
    ("answer", "state"),
    [(one[1], one[3]) for one in NOT_SENT if one[3]],
    ids=[one[0] for one in NOT_SENT if one[3]],
)
def test_the_state_of_scores_after_each_answer(
    telemetry: Telemetry,
    langfuse: FakeLangfuse,
    sender: Sender,
    clock: Clock,
    answer: Callable[[], Answer],
    state: str,
) -> None:
    langfuse.answers = [answer()]
    telemetry.record_score(trace_id=TRACE, name="escalated", value=True)
    assert sender.send_due() == 0
    assert score_counts(telemetry.engine) == {state: 1}
    clock.now += 100_000
    assert sender.send_due() == (1 if state == "pending" else 0)
    assert score_counts(telemetry.engine) == {"sent" if state == "pending" else state: 1}


def test_the_last_error_names_the_status_and_goes_after_a_success(
    telemetry: Telemetry, langfuse: FakeLangfuse, sender: Sender, clock: Clock
) -> None:
    langfuse.answers = [status(401)]
    emit("a")
    sender.send_due()
    assert "401" in (read_status(telemetry.engine).last_error or "")
    clock.now += 5
    sender.send_due()
    assert read_status(telemetry.engine).last_error is None


# Pauses


def test_each_failure_in_a_row_doubles_the_pause(
    telemetry: Telemetry, langfuse: FakeLangfuse, sender: Sender, clock: Clock
) -> None:
    pauses = [5, 10, 20, 40, 80, 160, 300, 300]
    langfuse.answers = [refused() for _ in pauses]
    emit("a")
    for count, pause in enumerate(pauses, start=1):
        sender.send_due()
        assert len(langfuse.requests) == count
        clock.now += pause - 1
        sender.send_due()
        assert len(langfuse.requests) == count, f"sent before {pause} seconds had passed"
        clock.now += 1
    assert sender.send_due() == 1
    # A success starts the pauses again from the beginning.
    langfuse.answers = [refused()]
    emit("b")
    sender.send_due()
    clock.now += 5
    assert sender.send_due() == 1
    assert span_states(telemetry.engine) == {"a": "sent", "b": "sent"}


@pytest.mark.parametrize(
    ("header", "pause"), [("120", 120), ("2", 5), ("soon", 5), ("-7", 5), ("", 5)]
)
def test_retry_after_is_kept_also_by_new_spans_and_scores(
    telemetry: Telemetry,
    langfuse: FakeLangfuse,
    sender: Sender,
    clock: Clock,
    header: str,
    pause: int,
) -> None:
    langfuse.answers = [status(429, **{"Retry-After": header})]
    emit("a")
    sender.send_due()
    emit("new")
    telemetry.record_score(trace_id=TRACE, name="escalated", value=True)
    clock.now += pause - 1
    assert sender.send_due() == 0
    assert len(langfuse.requests) == 1
    clock.now += 1
    assert sender.send_due() == 3
    assert span_states(telemetry.engine) == {"a": "sent", "new": "sent"}


@pytest.mark.parametrize("code", [401, 404, 503])
def test_retry_after_is_kept_after_any_failed_answer(
    telemetry: Telemetry, langfuse: FakeLangfuse, sender: Sender, clock: Clock, code: int
) -> None:
    langfuse.answers = [status(code, **{"Retry-After": "120"})]
    emit("a")
    sender.send_due()
    emit("new")
    clock.now += 119
    assert sender.send_due() == 0
    assert len(langfuse.requests) == 1
    clock.now += 1
    assert sender.send_due() >= 1
    assert span_states(telemetry.engine)["new"] == "sent"


@pytest.mark.parametrize("code", [503, 404])
def test_an_outage_or_a_wrong_url_does_not_use_up_the_queue(
    telemetry: Telemetry, langfuse: FakeLangfuse, clock: Clock, code: int
) -> None:
    langfuse.answers = [status(code)]
    sender = make_sender(telemetry, langfuse, clock, max_request_bytes=4_000)
    for number in range(20):
        emit(f"span-{number}", text="x" * 500)
    telemetry.record_score(trace_id=TRACE, name="escalated", value=True)
    sender.send_due()
    assert len(langfuse.requests) == 1
    states = list(span_states(telemetry.engine).values())
    assert states.count("pending") == 20 - len(langfuse.batches[0])
    assert score_counts(telemetry.engine) == {"pending": 1}
    sender.close()


# Claims


def test_rows_are_claimed_before_the_request_and_no_transaction_is_open(
    telemetry: Telemetry, langfuse: FakeLangfuse, clock: Clock
) -> None:
    seen: list[Any] = []

    def look(_request: httpx2.Request) -> httpx2.Response:
        seen.append(span_states(telemetry.engine))
        with telemetry.engine.connect() as other:
            other.exec_driver_sql("PRAGMA busy_timeout=0")
            other.exec_driver_sql("BEGIN IMMEDIATE")
            other.exec_driver_sql("ROLLBACK")
            other.exec_driver_sql("PRAGMA busy_timeout=30000")
        # A second sender, and spans that end meanwhile.
        second = make_sender(telemetry, others, clock)
        seen.append(second.send_due())
        emit("late")
        return httpx2.Response(200, json={})

    others = FakeLangfuse()
    langfuse.answers = [look]
    ids = {emit("a"), emit("b")}
    sender = make_sender(telemetry, langfuse, clock)
    sender.send_due()
    sender.send_due()
    assert seen == [{"a": "sending", "b": "sending"}, 0]
    assert others.requests == []
    assert set(langfuse.batches[0]) == ids
    assert sum(len(batch) for batch in langfuse.batches) == 3
    assert set(span_states(telemetry.engine).values()) == {"sent"}


def test_rows_left_in_sending_become_uncertain_and_are_never_resent(
    telemetry: Telemetry, langfuse: FakeLangfuse, clock: Clock
) -> None:
    def killed(_request: httpx2.Request) -> httpx2.Response:
        raise SystemExit(1)

    langfuse.answers = [killed]
    emit("a")
    with pytest.raises(SystemExit):
        make_sender(telemetry, langfuse, clock).send_due()
    assert span_states(telemetry.engine) == {"a": "sending"}
    emit("b")
    restarted = make_sender(telemetry, langfuse, clock)
    restarted.recover()
    assert span_states(telemetry.engine) == {"a": "uncertain", "b": "pending"}
    clock.now += 100_000
    assert restarted.send_due() == 1
    restarted.recover()
    assert span_states(telemetry.engine) == {"a": "uncertain", "b": "sent"}
    assert [len(batch) for batch in langfuse.batches] == [1, 1]


def test_a_score_left_in_sending_is_sent_again(
    telemetry: Telemetry, langfuse: FakeLangfuse, clock: Clock
) -> None:
    def killed(_request: httpx2.Request) -> httpx2.Response:
        raise SystemExit(1)

    langfuse.answers = [killed]
    telemetry.record_score(trace_id=TRACE, name="escalated", value=False)
    with pytest.raises(SystemExit):
        make_sender(telemetry, langfuse, clock).send_due()
    assert score_counts(telemetry.engine) == {"sending": 1}
    clock.now += 86_400
    restarted = make_sender(telemetry, langfuse, clock)
    restarted.recover()
    assert score_counts(telemetry.engine) == {"pending": 1}
    assert restarted.send_due() == 1
    assert langfuse.score_batches[0] == langfuse.score_batches[1]


# Size


def test_requests_stay_under_the_limit(
    telemetry: Telemetry, langfuse: FakeLangfuse, clock: Clock
) -> None:
    assert outbox.MAX_REQUEST_BYTES == 5_000_000
    sender = make_sender(telemetry, langfuse, clock, max_request_bytes=20_000)
    ids = [emit(f"span-{number}", text="€" * 400) for number in range(30)]
    too_large = emit("too large", text="x" * 20_000)
    for repeat in range(200):
        telemetry.record_score(trace_id=TRACE, name="outcome", value="correct", repeat=repeat)
    assert sender.send_due() == 230
    assert all(len(body_of(request)) <= 20_000 for request in langfuse.requests)
    sent = [one for batch in langfuse.batches for one in batch]
    assert sorted(sent) == sorted(ids)
    assert 1 < len(langfuse.batches) < 30
    assert 1 < len(langfuse.score_batches) < 200
    assert too_large not in sent
    states = span_states(telemetry.engine)
    assert states.pop("too large") == "failed"
    assert set(states.values()) == {"sent"}


# Whether to send


@pytest.mark.parametrize(
    ("changes", "environ", "expected"),
    [
        ({}, {}, "on"),
        ({"langfuse_public_key": None}, {}, "not_configured"),
        ({"langfuse_secret_key": None}, {}, "not_configured"),
        ({"model_mode": "replay"}, {}, "replay"),
        ({}, {"CI": "true"}, "ci"),
        ({}, {"PYTEST_CURRENT_TEST": "test_x (call)"}, "test"),
        ({"model_mode": "replay"}, {"CI": "true"}, "replay"),
        ({"langfuse_secret_key": None}, {"CI": "true"}, "ci"),
    ],
)
def test_a_sender_exists_only_when_everything_allows_it(
    telemetry: Telemetry,
    langfuse: FakeLangfuse,
    changes: dict[str, Any],
    environ: dict[str, str],
    expected: str,
) -> None:
    settings = make_settings(**changes)
    assert delivery(settings, environ) == expected
    made = outbox.make_sender(
        settings, telemetry.engine, environ=environ, transport=langfuse.transport
    )
    assert (made is not None) == (expected == "on")
    if made is not None:
        emit("a")
        assert made.send_due() == 1
        made.close()


def test_the_real_environment_of_a_test_stops_sending(telemetry: Telemetry) -> None:
    assert "PYTEST_CURRENT_TEST" in os.environ
    assert delivery(make_settings()) in ("test", "ci")
    assert outbox.make_sender(make_settings(), telemetry.engine) is None


def test_without_keys_everything_is_stored_and_waits(clock: Clock) -> None:
    settings = make_settings(langfuse_public_key=None, langfuse_secret_key=None)
    telemetry = start_telemetry(settings, clock=clock)
    emit("a")
    telemetry.record_score(trace_id=TRACE, name="escalated", value=True)
    assert span_states(telemetry.engine) == {"a": "pending"}
    assert score_counts(telemetry.engine) == {"pending": 1}
    telemetry.close()


# The connection, and the keys


def test_requests_use_the_operating_systems_certificates(
    telemetry: Telemetry, langfuse: FakeLangfuse, monkeypatch: pytest.MonkeyPatch
) -> None:
    contexts: list[Any] = []

    def transport(*, verify: ssl.SSLContext, **_other: object) -> httpx2.MockTransport:
        contexts.append(verify)
        return langfuse.transport

    monkeypatch.setattr(httpx2, "HTTPTransport", transport)
    settings = make_settings(langfuse_base_url=f"{BASE_URL}/")
    sender = outbox.make_sender(settings, telemetry.engine, environ={})
    assert sender is not None
    emit("a")
    telemetry.record_score(trace_id=TRACE, name="escalated", value=True)
    assert sender.send_due() == 2
    assert contexts
    assert all(isinstance(one, truststore.SSLContext) for one in contexts)
    sender.close()


@pytest.mark.parametrize("case", ["echoed", "raised", "warning"])
def test_keys_appear_nowhere(
    telemetry: Telemetry,
    langfuse: FakeLangfuse,
    sender: Sender,
    caplog: pytest.LogCaptureFixture,
    case: str,
) -> None:
    text = f"cannot use {PUBLIC_KEY} with {SECRET_KEY} in Authorization: Basic {BASIC}"
    answers: dict[str, Answer] = {
        "echoed": httpx2.Response(400, json={"message": text}),
        "raised": httpx2.ReadTimeout(text),
        "warning": otlp_answer(1, text),
    }
    langfuse.answers = [answers[case]]
    emit("a")
    with caplog.at_level(logging.INFO):
        sender.send_due()
    status = read_status(telemetry.engine)
    assert status.last_error
    seen = (caplog.text + repr(sender) + repr(vars(sender)) + repr(status)).encode()
    for key in (PUBLIC_KEY, SECRET_KEY, BASIC):
        assert key.encode() not in seen
        assert key.encode() not in files_of(telemetry.engine)


def test_an_error_of_the_comparison_holds_no_key(
    telemetry: Telemetry, langfuse: FakeLangfuse
) -> None:
    emit("a")
    langfuse.answers = [httpx2.Response(401, json={"message": f"bad {SECRET_KEY} {BASIC}"})]
    with pytest.raises(outbox.CompareError, match="401") as caught:
        outbox.compare_run(
            telemetry.engine,
            run_id=RUN,
            base_url=BASE_URL,
            public_key=SecretStr(PUBLIC_KEY),
            secret_key=SecretStr(SECRET_KEY),
            transport=langfuse.transport,
        )
    shown = "".join(traceback.format_exception(caught.value))
    assert SECRET_KEY not in shown
    assert BASIC not in shown


def test_a_span_that_langfuse_kept_before_a_timeout_is_not_sent_twice(
    telemetry: Telemetry, langfuse: FakeLangfuse, sender: Sender, clock: Clock
) -> None:
    """F-15: a second copy would double the cost."""
    langfuse.answers = [Stored(httpx2.ReadTimeout("slow"))]
    emit("a")
    sender.send_due()
    clock.now += 100_000
    sender.send_due()
    assert len(langfuse.observations) == 1
    assert span_states(telemetry.engine) == {"a": "uncertain"}
