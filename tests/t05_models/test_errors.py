"""Which errors can be retried, the provider pause, and keys that never leak."""

import json
import logging
import pickle
import traceback
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx2
import pytest
import sqlalchemy as sa
from t05_support import (
    OPENROUTER_KEY,
    START,
    SYSTEMS,
    TYPESAFE_KEY,
    Clock,
    FakeProvider,
    System,
    answer_message,
    ask,
    ask1,
    ask2,
    attempts,
    chat_body,
    good,
    jev_body,
    make_access,
    make_call,
    ok,
    refusal,
    snapshot,
)

from recon import models

both_systems = pytest.mark.parametrize("system", SYSTEMS)


@both_systems
@pytest.mark.parametrize(
    ("status", "retryable"),
    [
        (400, False),
        (401, False),
        (402, False),
        (403, False),
        (404, False),
        (408, True),
        (422, False),
        (429, True),
        (500, True),
        (502, True),
        (503, True),
        (529, True),
    ],
)
def test_http_errors(engine: sa.Engine, system: System, status: int, retryable: bool) -> None:
    """One request each: a second one would mean that SDK retries are on."""
    provider = FakeProvider([refusal(system, status)])
    with pytest.raises(models.ProviderError) as caught:
        ask(system, make_access(engine, provider))
    assert (caught.value.provider, caught.value.status) == (system, status)
    assert caught.value.retryable is retryable
    assert len(provider.requests) == 1


@both_systems
@pytest.mark.parametrize(
    "failure",
    [
        httpx2.ConnectError("refused"),
        httpx2.ReadTimeout("slow"),
        httpx2.RemoteProtocolError("closed"),
    ],
    ids=lambda failure: type(failure).__name__,
)
def test_no_answer_can_be_retried(engine: sa.Engine, system: System, failure: Exception) -> None:
    provider = FakeProvider([failure])
    with pytest.raises(models.ProviderError) as caught:
        ask(system, make_access(engine, provider))
    assert (caught.value.provider, caught.value.status) == (system, None)
    assert caught.value.retryable is True
    assert len(provider.requests) == 1


@pytest.mark.parametrize("place", ["top", "choice"])
@pytest.mark.parametrize(("code", "retryable"), [(502, True), (429, True), (403, False)])
def test_an_error_inside_a_200(engine: sa.Engine, place: str, code: int, retryable: bool) -> None:
    error = {"code": code, "message": "Provider returned error"}
    body: dict[str, Any] = {"error": error}
    if place == "choice":
        body = chat_body(answer_message("partial"), finish_reason="error", cost=None)
        body["choices"][0]["error"] = error
    with pytest.raises(models.ProviderError) as caught:
        ask2(make_access(engine, FakeProvider([ok(body)])))
    assert (caught.value.status, caught.value.retryable) == (code, retryable)
    (row,) = attempts(engine)
    assert row["status"] == "failed"


@pytest.mark.parametrize(
    ("system", "reply"),
    [
        ("typesafe", httpx2.Response(200, text="<html>gateway</html>")),
        ("typesafe", ok({"model": "jev-1.16.0"})),
        ("typesafe", ok(jev_body({"enough_evidence": {"type": "noul", "noul": 0.98}}))),
        ("openrouter", httpx2.Response(200, text="<html>gateway</html>")),
        ("openrouter", ok(chat_body() | {"choices": []})),
    ],
    ids=["jev-html", "jev-no-answers", "jev-one-missing", "chat-html", "chat-no-choices"],
)
def test_a_malformed_200(engine: sa.Engine, system: System, reply: httpx2.Response) -> None:
    with pytest.raises(models.ProviderError) as caught:
        ask(system, make_access(engine, FakeProvider([reply])))
    assert (caught.value.status, caught.value.retryable) == (200, True)
    (row,) = attempts(engine)
    assert row["status"] == "failed"


@pytest.mark.parametrize("case", ["no-key-1", "no-key-2", "no-questions"])
def test_calls_that_cannot_be_made(engine: sa.Engine, case: str) -> None:
    provider = FakeProvider()
    keyless = make_access(engine, provider, typesafe_api_key=None, openrouter_api_key=None)
    access = make_access(engine, provider)
    run: dict[str, Callable[[], object]] = {
        "no-key-1": lambda: ask1(keyless),
        "no-key-2": lambda: ask2(keyless),
        "no-questions": lambda: ask1(access, questions={}),
    }
    with pytest.raises(models.InvalidCall) as caught:
        run[case]()
    assert caught.value.retryable is False
    assert provider.requests == []
    assert attempts(engine) == []


# The pause


def fail(system: System, access: Any, provider: FakeProvider, status: int = 503) -> None:  # noqa: ANN401
    provider.replies.append(refusal(system, status))
    with pytest.raises(models.ProviderError):
        ask(system, access)


@both_systems
def test_five_failures_pause_only_that_provider(engine: sa.Engine, system: System) -> None:
    clock, provider = Clock(), FakeProvider()
    access = make_access(engine, provider, clock=clock)
    for _ in range(5):
        fail(system, access, provider)
    with pytest.raises(models.ProviderPaused) as caught:
        ask(system, access)
    assert (caught.value.provider, caught.value.retryable) == (system, True)
    assert caught.value.retry_after_seconds == pytest.approx(60)
    assert len(provider.requests) == len(attempts(engine)) == 5

    other: System = "openrouter" if system == "typesafe" else "typesafe"
    provider.replies.append(good(other))
    ask(other, access)

    clock.now = START + 59
    with pytest.raises(models.ProviderPaused) as caught:
        ask(system, access)
    assert caught.value.retry_after_seconds == pytest.approx(1)
    clock.now = START + 60
    provider.replies.append(good(system))
    ask(system, access)


def test_the_pause_follows_the_snapshot(engine: sa.Engine) -> None:
    clock, provider = Clock(), FakeProvider()
    access = make_access(engine, provider, clock=clock)
    limits = {"provider_failures": 2, "provider_pause_seconds": 10}
    call = make_call(settings=snapshot(limits=limits))
    for _ in range(2):
        provider.replies.append(refusal("openrouter", 500))
        with pytest.raises(models.ProviderError):
            ask2(access, call)
    with pytest.raises(models.ProviderPaused):
        ask2(access, call)
    clock.now += 10
    provider.replies.append(good("openrouter"))
    ask2(access, call)


@pytest.mark.parametrize("output", ["valid", "invalid"])
def test_a_response_resets_the_count(engine: sa.Engine, output: str) -> None:
    provider = FakeProvider()
    access = make_access(engine, provider)
    for _ in range(4):
        fail("openrouter", access, provider)
    if output == "valid":
        provider.replies.append(good("openrouter"))
        ask2(access)
    else:
        provider.replies.append(ok(chat_body(answer_message("not JSON"))))
        with pytest.raises(models.InvalidOutput):
            ask2(access)
    call = make_call(turn=1)
    for _ in range(4):
        provider.replies.append(refusal("openrouter", 503))
        with pytest.raises(models.ProviderError):
            ask2(access, call)
    provider.replies.append(good("openrouter"))
    ask2(access, call)


def test_only_retryable_failures_count(engine: sa.Engine) -> None:
    provider = FakeProvider()
    access = make_access(engine, provider)
    for _ in range(4):
        fail("openrouter", access, provider)
    for _ in range(6):
        fail("openrouter", access, provider, status=400)
    fail("openrouter", access, provider)  # the fifth in a row
    with pytest.raises(models.ProviderPaused):
        ask2(access)


def test_one_failure_after_the_pause_pauses_again(engine: sa.Engine) -> None:
    clock, provider = Clock(), FakeProvider()
    access = make_access(engine, provider, clock=clock)
    for _ in range(5):
        fail("openrouter", access, provider)
    clock.now += 60
    fail("openrouter", access, provider)
    with pytest.raises(models.ProviderPaused) as caught:
        ask2(access)
    assert caught.value.retry_after_seconds == pytest.approx(60)


def test_saved_answers_are_served_during_a_pause(engine: sa.Engine) -> None:
    provider = FakeProvider([good("openrouter")])
    access = make_access(engine, provider)
    first = ask2(access)
    for _ in range(5):
        provider.replies.append(refusal("openrouter", 503))
        with pytest.raises(models.ProviderError):
            ask2(access, make_call(turn=1))
    with pytest.raises(models.ProviderPaused):
        ask2(access, make_call(turn=1))
    assert ask2(access).attempt_id == first.attempt_id


# What errors carry


def provoke(kind: type[models.ModelError], engine: sa.Engine) -> models.ModelError:
    """Cause an error through the public calls."""
    provider = FakeProvider()
    access = make_access(engine, provider)
    if kind is models.LimitExceeded:
        access = make_access(engine, provider, budget=lambda: 0)
    elif kind is models.InvalidCall:
        access = make_access(engine, provider, openrouter_api_key=None)
    elif kind is models.InvalidOutput:
        provider.replies.append(ok(chat_body(answer_message("not JSON"))))
    elif kind is models.ProviderPaused:
        for _ in range(5):
            fail("openrouter", access, provider)
    elif kind is models.ProviderError:
        provider.replies.append(refusal("openrouter", 401))
    call = make_call(settings=snapshot("replay")) if kind is models.UnknownRequest else make_call()
    with pytest.raises(kind) as caught:
        ask2(access, call)
    return caught.value


@pytest.mark.parametrize(
    ("kind", "names"),
    [
        (models.ProviderError, ("provider", "status")),
        (models.ProviderPaused, ("provider", "retry_after_seconds")),
        (models.LimitExceeded, ("limit",)),
        (models.InvalidOutput, ("reason", "message", "attempt_id")),
        (models.UnknownRequest, ("request_hash", "repeat")),
        (models.InvalidCall, ()),
    ],
    ids=lambda value: value.__name__ if isinstance(value, type) else "",
)
def test_errors_survive_pickling(
    engine: sa.Engine, kind: type[models.ModelError], names: tuple[str, ...]
) -> None:
    error = provoke(kind, engine)
    copy = pickle.loads(pickle.dumps(error))  # noqa: S301 - our own bytes
    assert type(copy) is kind
    assert isinstance(copy, models.ModelError)
    assert str(copy) == str(error) != ""
    for name in ("retryable", *names):
        assert getattr(copy, name) == getattr(error, name)


@both_systems
@pytest.mark.parametrize("outcome", ["good", "echo", "connection"])
def test_keys_and_headers_never_leak(
    engine: sa.Engine,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    system: System,
    outcome: str,
) -> None:
    key = TYPESAFE_KEY if system == "typesafe" else OPENROUTER_KEY
    reply = {
        "good": good(system),
        "echo": refusal(system, 401, f"Invalid credentials: {key}"),
        "connection": httpx2.ConnectError(f"cannot send Bearer {key}"),
    }[outcome]
    provider = FakeProvider([reply])
    folder = tmp_path / "recordings"
    access = make_access(engine, provider, recordings=folder, record=True)
    texts = [repr(access), str(vars(make_call()))]
    with caplog.at_level(logging.INFO):
        if outcome == "good":
            texts.append(repr(ask(system, access)))
        else:
            with pytest.raises(models.ProviderError) as caught:
                ask(system, access)
            error = caught.value
            texts += [str(error), repr(error), "".join(traceback.format_exception(error))]
            texts.append(pickle.dumps(error).decode("latin-1"))
    assert provider.requests[0].headers["authorization"] == f"Bearer {key}"
    texts.append(caplog.text)
    texts.append(json.dumps(attempts(engine)))
    recorded = [path.read_text(encoding="utf-8") for path in folder.glob("*")]
    assert len(recorded) == (1 if outcome == "good" else 0)
    for text in texts + recorded:
        assert TYPESAFE_KEY not in text
        assert OPENROUTER_KEY not in text
        assert "cookie-e81b" not in text


def test_the_providers_own_reason_is_kept(engine: sa.Engine) -> None:
    """OpenRouter says only "Provider returned error"; the reason is in `metadata.raw`."""
    raw = json.dumps({"error": {"message": f"schema is not supported, key {OPENROUTER_KEY}"}})
    body = {
        "error": {
            "message": "Provider returned error",
            "code": 400,
            "metadata": {"raw": raw, "provider_name": "Anthropic"},
        }
    }
    provider = FakeProvider([httpx2.Response(400, json=body)])
    with pytest.raises(models.ProviderError) as caught:
        ask2(make_access(engine, provider))
    (row,) = attempts(engine)
    for text in (str(caught.value), row["error"]):
        assert "schema is not supported" in text
        assert OPENROUTER_KEY not in text
