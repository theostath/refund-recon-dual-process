"""The time of a call is that of its request alone, and saving it can do no harm (D-13)."""

import os
import sqlite3
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx2
import pytest
import sqlalchemy as sa
import t05_support
from p3_support import drop_call_times, saved_times
from t05_support import (
    SYSTEMS,
    Clock,
    FakeProvider,
    Reply,
    SlowBody,
    System,
    add_attempt,
    answer_message,
    ask,
    ask2,
    attempts,
    chat_body,
    good,
    good_body,
    make_access,
    make_call,
    ok,
    refusal,
    snapshot,
    write_recording,
)

from recon import models, store

both_systems = pytest.mark.parametrize("system", SYSTEMS)


class Killed(BaseException):
    """Stands for a killed process: no `except Exception` can handle it."""


def after(
    timer: Clock, seconds: float, reply: Reply
) -> Callable[[httpx2.Request], httpx2.Response]:
    """A reply that takes this long."""

    def wait(_request: httpx2.Request) -> httpx2.Response:
        timer.now += seconds
        if isinstance(reply, Exception):
            raise reply
        assert isinstance(reply, httpx2.Response)
        return reply

    return wait


def slow_body(system: System, timer: Clock, seconds: float, chunks: int = 10) -> httpx2.Response:
    """The usual good response, whose chunks each take this long."""
    content = httpx2.Response(200, json=good_body(system)).content
    size = len(content) // chunks + 1
    pieces = [content[start : start + size] for start in range(0, len(content), size)]
    assert len(pieces) == chunks
    headers = {"content-type": "application/json"}
    return httpx2.Response(200, headers=headers, stream=SlowBody(pieces, seconds, timer))


def everything_else_takes_time(engine: sa.Engine, timer: Clock) -> dict[str, Any]:
    """Every wait for the lock takes 5 s, every statement 1 s, and our own code some too."""

    def statement(_c: object, _k: object, text: str, *_rest: object) -> None:
        timer.now += 5 if text == "BEGIN IMMEDIATE" else 1

    sa.event.listen(engine, "before_cursor_execute", statement)

    def passes(seconds: float, value: Any) -> Callable[..., Any]:  # noqa: ANN401 - any value
        def run(*_arguments: object) -> Any:  # noqa: ANN401 - any value
            timer.now += seconds
            return value

        return run

    return {
        "monotonic": timer,
        "budget": passes(3, t05_support.DOLLAR),
        "clock": passes(2, t05_support.START),
        "crash": passes(7, None),
    }


# What is measured


@both_systems
def test_only_the_request_is_measured(engine: sa.Engine, system: System) -> None:
    """0.25 s until the headers, and ten chunks of 0.1 s."""
    timer = Clock(1_000)
    provider = FakeProvider([after(timer, 0.25, slow_body(system, timer, 0.1))])
    access = make_access(engine, provider, **everything_else_takes_time(engine, timer))

    ask(system, access)

    assert timer.now > 1_020
    assert saved_times(engine) == [(1_250, "answered")]


@both_systems
def test_a_failed_request_is_measured_alone_too(engine: sa.Engine, system: System) -> None:
    timer = Clock(1_000)
    provider = FakeProvider([after(timer, 0.4, refusal(system, 500))])
    access = make_access(engine, provider, **everything_else_takes_time(engine, timer))

    with pytest.raises(models.ProviderError):
        ask(system, access)

    assert saved_times(engine) == [(400, "http_error")]


def test_the_wall_clock_does_not_matter(engine: sa.Engine) -> None:
    timer, wall = Clock(1_000), Clock()

    def reply(_request: httpx2.Request) -> httpx2.Response:
        timer.now += 0.2
        wall.now -= 3_600
        return good("typesafe")

    ask("typesafe", make_access(engine, FakeProvider([reply]), monotonic=timer, clock=wall))

    assert saved_times(engine) == [(200, "answered")]


@pytest.mark.parametrize(("seconds", "ms"), [(0.0006, 1), (0.0004, 0), (1.9996, 2_000)])
def test_milliseconds_are_rounded(engine: sa.Engine, seconds: float, ms: int) -> None:
    timer = Clock(0)
    provider = FakeProvider([after(timer, seconds, good("typesafe"))])

    ask("typesafe", make_access(engine, provider, monotonic=timer))

    assert saved_times(engine) == [(ms, "answered")]


def test_each_retry_has_its_own_row(engine: sa.Engine) -> None:
    timer = Clock(1_000)
    replies = [
        after(timer, 0.1, refusal("openrouter", 429)),
        after(timer, 0.2, refusal("openrouter", 503)),
        after(timer, 60, httpx2.ReadTimeout("slow")),
        after(timer, 1, good("openrouter")),
    ]
    access = make_access(engine, FakeProvider(list(replies)), monotonic=timer)
    for _ in range(3):
        with pytest.raises(models.ProviderError):
            ask2(access)
        timer.now += 30  # the pause between them

    assert ask2(access).reused is False
    assert ask2(access).reused is True  # which asks nobody

    assert saved_times(engine) == [
        (100, "http_error"),
        (200, "http_error"),
        (60_000, "timeout"),
        (1_000, "answered"),
    ]


# How a call can end


@both_systems
@pytest.mark.parametrize("status", [400, 408, 429, 500, 504])
def test_an_http_error(engine: sa.Engine, system: System, status: int) -> None:
    """A gateway that gave up is an answer with a status, and not our own limit."""
    with pytest.raises(models.ProviderError):
        ask(system, make_access(engine, FakeProvider([refusal(system, status)])))
    assert saved_times(engine) == [(0, "http_error")]


BROKEN = {
    "jev-html": ("typesafe", httpx2.Response(200, text="<html>gateway</html>")),
    "jev-no-answers": ("typesafe", ok({"model": "jev-1.16.0"})),
    "chat-html": ("openrouter", httpx2.Response(200, text="<html>gateway</html>")),
    "chat-no-choices": ("openrouter", ok(chat_body() | {"choices": []})),
    "chat-error-inside": ("openrouter", ok({"error": {"code": 502, "message": "no"}})),
}


@pytest.mark.parametrize("name", BROKEN)
def test_a_broken_answer(engine: sa.Engine, name: str) -> None:
    system, reply = BROKEN[name]
    timer = Clock(0)
    provider = FakeProvider([after(timer, 0.3, reply)])
    with pytest.raises(models.ProviderError):
        ask(system, make_access(engine, provider, monotonic=timer))  # type: ignore[arg-type]
    assert saved_times(engine) == [(300, "broken_answer")]


@pytest.mark.parametrize(
    "body",
    [chat_body(finish_reason="length"), chat_body(answer_message("not the schema"))],
    ids=["cut-off", "schema"],
)
def test_an_answer_that_we_cannot_use_is_an_answer(engine: sa.Engine, body: dict[str, Any]) -> None:
    """The model did its work and is paid for it; how long that took is its latency."""
    with pytest.raises(models.InvalidOutput):
        ask2(make_access(engine, FakeProvider([ok(body)])))
    assert saved_times(engine) == [(0, "answered")]


@both_systems
@pytest.mark.parametrize("failure", [httpx2.ConnectError("no"), httpx2.RemoteProtocolError("no")])
def test_no_answer(engine: sa.Engine, system: System, failure: Exception) -> None:
    timer = Clock(0)
    provider = FakeProvider([after(timer, 0.05, failure)])
    with pytest.raises(models.ProviderError):
        ask(system, make_access(engine, provider, monotonic=timer))
    assert saved_times(engine) == [(50, "no_answer")]


# The limit


@both_systems
def test_a_body_that_is_given_up_at_the_limit(engine: sa.Engine, system: System) -> None:
    """Chunks of 6.1 s: the tenth ends at 61 s, after the limit of 60 s."""
    timer = Clock(1_000)
    provider = FakeProvider([slow_body(system, timer, 6.1)])
    with pytest.raises(models.ProviderError):
        ask(system, make_access(engine, provider, monotonic=timer))
    assert saved_times(engine) == [(61_000, "timeout")]


@both_systems
@pytest.mark.parametrize("failure", [httpx2.ReadTimeout("slow"), httpx2.ConnectTimeout("slow")])
@pytest.mark.parametrize("seconds", [59.99, 60])
def test_a_timeout_of_the_library(
    engine: sa.Engine, system: System, failure: Exception, seconds: float
) -> None:
    """Its clock is not ours, and may show a little less."""
    timer = Clock(0)
    provider = FakeProvider([after(timer, seconds, failure)])
    with pytest.raises(models.ProviderError):
        ask(system, make_access(engine, provider, monotonic=timer))
    assert saved_times(engine) == [(round(seconds * 1000), "timeout")]


def test_an_error_that_comes_after_the_limit_is_a_timeout(engine: sa.Engine) -> None:
    timer = Clock(0)
    provider = FakeProvider([after(timer, 10, refusal("openrouter", 500))])
    call = make_call(settings=snapshot(limits={"call_timeout_seconds": 10}))
    with pytest.raises(models.ProviderError):
        ask2(make_access(engine, provider, monotonic=timer), call)
    assert saved_times(engine) == [(10_000, "timeout")]


# Calls without a time


@pytest.mark.parametrize(
    "point", ["mid_model_call", "during the request", "after_response_before_save"]
)
def test_a_killed_call_has_no_time(engine: sa.Engine, point: str) -> None:
    def crash(reached: str, _call: models.Call) -> None:
        if reached == point:
            raise Killed

    def reply(_request: httpx2.Request) -> httpx2.Response:
        if point == "during the request":
            raise Killed
        return good("openrouter")

    with pytest.raises(Killed):
        ask2(make_access(engine, FakeProvider([reply]), crash=crash))

    assert [row["status"] for row in attempts(engine)] == ["started"]
    assert saved_times(engine) == []

    ask2(make_access(engine, FakeProvider([good("openrouter")])))
    assert saved_times(engine) == [(0, "answered")]


@pytest.mark.integration
def test_a_killed_process_leaves_no_time(engine: sa.Engine, tmp_path: Path) -> None:
    """A real process that ends without cleaning up, once the answer is there."""
    program = Path(t05_support.__file__).with_name("t05_worker.py")
    done = subprocess.run(
        [
            sys.executable,
            str(program),
            "crash",
            str(tmp_path / "application.sqlite"),
            "after_response_before_save",
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        env=os.environ | {"PYTHONUTF8": "1"},
    )
    assert done.returncode == 9, done.stderr
    assert [row["status"] for row in attempts(engine)] == ["started"]
    assert saved_times(engine) == []


@both_systems
def test_a_replayed_call_has_no_time(engine: sa.Engine, tmp_path: Path, system: System) -> None:
    folder, timer = tmp_path / "recordings", Clock(0)

    def sleep(seconds: float) -> None:
        timer.now += seconds

    replayed = {
        "recordings": folder,
        "replay_delay_seconds": 2,
        "sleep": sleep,
        "monotonic": timer,
        "typesafe_api_key": None,
        "openrouter_api_key": None,
    }
    call = make_call(settings=snapshot("replay"))
    with pytest.raises(models.UnknownRequest) as caught:
        ask(system, make_access(engine, **replayed), call)
    write_recording(folder, caught.value.request_hash, 0, system, good_body(system))

    ask(system, make_access(engine, **replayed), call)

    assert [(row["mode"], row["status"]) for row in attempts(engine)] == [("replay", "completed")]
    assert saved_times(engine) == []


def test_a_replayed_call_that_fails_has_no_time(engine: sa.Engine, tmp_path: Path) -> None:
    folder = tmp_path / "recordings"
    replayed = {"recordings": folder, "typesafe_api_key": None, "openrouter_api_key": None}
    call = make_call(settings=snapshot("replay"))
    with pytest.raises(models.UnknownRequest) as caught:
        ask2(make_access(engine, **replayed), call)
    broken = chat_body() | {"choices": []}
    write_recording(folder, caught.value.request_hash, 0, "openrouter", broken)

    with pytest.raises(models.ProviderError):
        ask2(make_access(engine, **replayed), call)

    assert [row["status"] for row in attempts(engine)] == ["failed"]
    assert saved_times(engine) == []


# A time that cannot be saved


def _no_table(engine: sa.Engine) -> None:
    with store.write_session(engine) as session:
        drop_call_times(session)


def _trigger(engine: sa.Engine, how: str) -> None:
    with store.write_session(engine) as session:
        session.execute(
            sa.text(
                "CREATE TRIGGER refuse BEFORE INSERT ON call_times "
                f"BEGIN SELECT RAISE({how}, 'no'); END"
            )
        )


def _locked(engine: sa.Engine) -> None:
    def statement(_c: object, _k: object, text: str, *_rest: object) -> None:
        if "call_times" in text:
            raise sa.exc.OperationalError(text, {}, Exception("database is locked"))

    sa.event.listen(engine, "before_cursor_execute", statement)


TROUBLES: dict[str, Callable[[sa.Engine], None]] = {
    "no table": _no_table,
    "refused": lambda engine: _trigger(engine, "ABORT"),
    # What SQLite does by itself when the disk is full: the whole transaction is undone.
    "rolled back": lambda engine: _trigger(engine, "ROLLBACK"),
    "locked": _locked,
}
troubles = pytest.mark.parametrize("trouble", TROUBLES)


def without_id(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Attempts as they can be compared between databases."""
    return [{name: value for name, value in row.items() if name != "id"} for row in rows]


@pytest.fixture
def pair(engine: sa.Engine, tmp_path: Path) -> Any:  # noqa: ANN401 - a generator of engines
    """Two equal databases: one for the trouble, and one to compare with."""
    other = store.make_engine(tmp_path / "other.sqlite")
    store.init_db(other)
    yield engine, other
    other.dispose()


@both_systems
@troubles
def test_a_paid_answer_survives_a_time_that_cannot_be_saved(
    pair: tuple[sa.Engine, sa.Engine], system: System, trouble: str
) -> None:
    troubled, healthy = pair
    TROUBLES[trouble](troubled)
    answers = []
    for engine in pair:
        provider = FakeProvider([good(system)])
        access = make_access(engine, provider)
        first, again = ask(system, access), ask(system, access)
        assert (first.reused, again.reused) == (False, True)
        assert first.attempt_id == again.attempt_id
        answers.append(first.request_hash)

    assert answers[0] == answers[1]
    assert without_id(attempts(troubled)) == without_id(attempts(healthy))
    assert attempts(troubled)[0]["status"] == "completed"
    assert saved_times(healthy) == [(0, "answered")]


@troubles
def test_a_failed_call_stays_the_same_failure(
    pair: tuple[sa.Engine, sa.Engine], trouble: str
) -> None:
    """The error decides whether the case goes on, and the pause counts the failures."""
    TROUBLES[trouble](pair[0])
    seen = []
    for engine in pair:
        settings = snapshot(limits={"provider_failures": 2})
        access = make_access(
            engine, FakeProvider([refusal("openrouter", 503), refusal("openrouter", 503)])
        )
        errors: list[tuple[type[Exception], str]] = []
        for _ in range(3):
            with pytest.raises(models.ModelError) as caught:
                ask2(access, make_call(settings=settings))
            errors.append((type(caught.value), str(caught.value)))
        seen.append((errors, without_id(attempts(engine))))

    assert seen[0] == seen[1]
    assert [kind for kind, _ in seen[0][0]] == [
        models.ProviderError,
        models.ProviderError,
        models.ProviderPaused,
    ]
    assert saved_times(pair[1]) == [(0, "http_error")] * 2


# Databases from before


def test_an_existing_database_gets_the_table(tmp_path: Path) -> None:
    engine = store.make_engine(tmp_path / "old.sqlite")
    old = [table for name, table in store.metadata.tables.items() if name != "call_times"]
    with store.write_session(engine) as session:
        store.metadata.create_all(session.connection(), tables=old)
    add_attempt(engine, finished_at=1)
    before = attempts(engine)
    assert not sa.inspect(engine).has_table("call_times")

    store.init_db(engine)
    store.init_db(engine)

    assert sa.inspect(engine).has_table("call_times")
    assert attempts(engine) == before
    assert saved_times(engine) == []
    ask2(make_access(engine, FakeProvider([good("openrouter")])))
    assert saved_times(engine) == [(0, "answered")]
    engine.dispose()


def test_the_table(engine: sa.Engine) -> None:
    table = store.metadata.tables["call_times"]
    assert store.call_times is table
    found = {column["name"]: column for column in sa.inspect(engine).get_columns("call_times")}
    assert {"attempt_id", "elapsed_ms", "outcome"} <= set(found)
    for name, column in found.items():
        required = name in {"attempt_id", "elapsed_ms", "outcome"}
        assert column["nullable"] is not required, name
    keys = sa.inspect(engine).get_pk_constraint("call_times")["constrained_columns"]
    assert keys == ["attempt_id"]


def test_a_paid_answer_waits_a_moment_only_for_its_time(engine: sa.Engine) -> None:
    """Another writer takes the lock when the answer is saved, and keeps it."""
    waits: list[int] = []
    other = sqlite3.connect(str(engine.url.database), isolation_level=None)

    def statement(_c: object, _k: object, text: str, *_rest: object) -> None:
        if text.startswith("PRAGMA busy_timeout="):
            waits.append(int(text.partition("=")[2]))
            if len(waits) == 1:
                other.execute("BEGIN IMMEDIATE")

    sa.event.listen(engine, "before_cursor_execute", statement)
    try:
        answer = ask2(make_access(engine, FakeProvider([good("openrouter")])))
    finally:
        other.close()

    assert answer.reused is False
    assert waits == [1_000, store.BUSY_TIMEOUT_MS]  # and then as patient as before
    assert [row["status"] for row in attempts(engine)] == ["completed"]
    assert saved_times(engine) == []
