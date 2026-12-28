"""What is saved for each call, and when; and which attempts are reused."""

import os
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx2
import pytest
import sqlalchemy as sa
from t05_support import (
    HAIKU,
    JEV,
    START,
    SYSTEM1_COST,
    SYSTEM2_COST,
    SYSTEMS,
    Clock,
    FakeProvider,
    System,
    add_attempt,
    ask,
    ask1,
    ask2,
    attempts,
    chat_body,
    good,
    good_body,
    jev_body,
    make_access,
    make_call,
    ok,
    refusal,
    reserve_for,
    snapshot,
)

from recon import models

both_systems = pytest.mark.parametrize("system", SYSTEMS)


@both_systems
def test_the_row_is_committed_before_the_request(
    engine: sa.Engine, db_path: Path, system: System
) -> None:
    clock = Clock()
    seen: list[dict[str, Any]] = []

    def reply(_request: httpx2.Request) -> httpx2.Response:
        seen.extend(attempts(engine))
        # A write lock from outside shows that no transaction is open during the call.
        other = sqlite3.connect(db_path, timeout=0.2, isolation_level=None)
        other.execute("BEGIN IMMEDIATE")
        other.execute("ROLLBACK")
        other.close()
        clock.now += 2
        return good(system)

    provider = FakeProvider([reply])
    call = make_call(turn=2, revision=1, output_try=1, client_id="client-1")
    answer = ask(system, make_access(engine, provider, clock=clock), call)

    (before,) = seen
    model = JEV if system == "typesafe" else HAIKU
    expected = {
        "id": answer.attempt_id,
        "workflow_id": "case:run-1:case-1",
        "purpose": "first",
        "turn": 2,
        "revision": 1,
        "output_try": 1,
        "request_hash": answer.request_hash,
        "attempt_number": 1,
        "run_id": "run-1",
        "case_id": "case-1",
        "client_id": "client-1",
        "mode": "live",
        "status": "started",
        "provider": system,
        "model": model,
        "reserve_nusd": reserve_for(system, provider.body()),
        "cost_nusd": None,
        "response": None,
        "started_at": int(START * 1000),
        "finished_at": None,
    }
    assert {name: before[name] for name in expected} == expected
    assert int(before["process_id"]) == os.getpid()

    (after,) = attempts(engine)
    first = system == "typesafe"
    assert after == before | {
        "status": "completed",
        "served_model": model,
        "served_provider": None if first else "Anthropic",
        "input_tokens": 120 if first else 326,
        "output_tokens": 12 if first else 57,
        "cost_nusd": SYSTEM1_COST if first else SYSTEM2_COST,
        "response": good_body(system),
        "finished_at": int(START * 1000) + 2000,
    }
    assert answer.reused is False


@pytest.mark.parametrize(
    ("system", "body"),
    [("typesafe", jev_body(input_tokens=None)), ("openrouter", chat_body(cost=None))],
)
def test_a_response_without_a_cost_is_unknown_not_zero(
    engine: sa.Engine, system: System, body: dict[str, Any]
) -> None:
    ask(system, make_access(engine, FakeProvider([ok(body)])))
    (row,) = attempts(engine)
    assert (row["status"], row["cost_nusd"]) == ("completed", None)
    assert row["reserve_nusd"] > 0


def test_a_cost_above_the_reserve_is_saved_as_it_is(engine: sa.Engine) -> None:
    ask1(make_access(engine, FakeProvider([ok(jev_body(input_tokens=60_000))])))
    (row,) = attempts(engine)
    assert row["cost_nusd"] == 60_000 * 42 > row["reserve_nusd"]


@both_systems
@pytest.mark.parametrize(
    ("reply", "cost"),
    [
        (lambda system: refusal(system, 429), 0),
        (lambda system: refusal(system, 400), 0),
        (lambda system: refusal(system, 408), None),
        (lambda system: refusal(system, 500), None),
        (lambda _system: httpx2.ReadTimeout("slow"), None),
    ],
    ids=["429", "400", "408", "500", "timeout"],
)
def test_a_failed_attempt(
    engine: sa.Engine,
    system: System,
    reply: Callable[[System], httpx2.Response | Exception],
    cost: int | None,
) -> None:
    access = make_access(engine, FakeProvider([reply(system)]))
    with pytest.raises(models.ProviderError):
        ask(system, access)
    (row,) = attempts(engine)
    assert (row["status"], row["cost_nusd"]) == ("failed", cost)
    assert row["error"]
    assert row["reserve_nusd"] > 0
    assert row["finished_at"] == int(START * 1000)


@both_systems
def test_a_completed_attempt_is_reused(engine: sa.Engine, system: System) -> None:
    provider = FakeProvider([good(system)])
    first = ask(system, make_access(engine, provider))
    saved = attempts(engine)
    # Another process, later, with no money left.
    later = make_access(engine, provider, budget=lambda: 0, clock=Clock(START + 9_000))
    again = ask(system, later)
    assert again.reused is True
    assert again.attempt_id == first.attempt_id
    if system == "typesafe":
        assert (again.choices, again.yes_no) == (first.choices, first.yes_no)
    else:
        assert (again.message, again.output) == (first.message, first.output)
    assert len(provider.requests) == 1
    assert attempts(engine) == saved


@pytest.mark.parametrize(
    "change",
    [
        {"workflow_id": "case:run-1:case-2"},
        {"purpose": "check"},
        {"turn": 1},
        {"revision": 1},
        {"output_try": 1},
    ],
    ids=lambda change: next(iter(change)),
)
def test_another_call_key_is_a_new_call(engine: sa.Engine, change: dict[str, Any]) -> None:
    provider = FakeProvider([good("openrouter"), good("openrouter")])
    access = make_access(engine, provider)
    first, second = ask2(access), ask2(access, make_call(**change))
    assert second.reused is False
    assert second.request_hash == first.request_hash
    assert len(provider.requests) == 2
    assert [row["attempt_number"] for row in attempts(engine)] == [1, 1]


def test_another_request_is_a_new_call(engine: sa.Engine) -> None:
    provider = FakeProvider([good("typesafe"), good("typesafe")])
    access = make_access(engine, provider)
    first, second = ask1(access), ask1(access, state={"notes": ["Another note."]})
    assert second.reused is False
    assert second.request_hash != first.request_hash
    assert [row["attempt_number"] for row in attempts(engine)] == [1, 1]


@both_systems
def test_failed_attempts_are_not_reused_and_numbers_grow(engine: sa.Engine, system: System) -> None:
    provider = FakeProvider([refusal(system, 503), refusal(system, 429), good(system)])
    access = make_access(engine, provider)
    for _ in range(2):
        with pytest.raises(models.ProviderError):
            ask(system, access)
    ask(system, access)
    rows = attempts(engine)
    assert [row["attempt_number"] for row in rows] == [1, 2, 3]
    assert [row["status"] for row in rows] == ["failed", "failed", "completed"]
    assert len({row["request_hash"] for row in rows}) == 1


def test_modes_and_runs_are_kept_apart(engine: sa.Engine) -> None:
    """A row that differs only in its workflow does not raise the attempt number."""
    provider = FakeProvider([good("openrouter")])
    access = make_access(engine, provider)
    first = ask2(access)
    add_attempt(engine, request_hash=first.request_hash, attempt_number=7)
    provider.replies.append(good("openrouter"))
    ask2(access, make_call(workflow_id="case:run-2:case-1", settings=snapshot()))
    assert attempts(engine)[-1]["attempt_number"] == 1
