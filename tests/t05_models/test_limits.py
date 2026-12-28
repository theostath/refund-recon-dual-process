"""The reserve, the three limits, and races against them (AC-12)."""

import json
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier, Condition
from typing import Any

import httpx2
import pytest
import sqlalchemy as sa
from t05_support import (
    JEV,
    MAX_TOKENS,
    MESSAGES,
    START,
    SYSTEM1_COST,
    TOOL,
    Clock,
    FakeProvider,
    add_attempt,
    answer_message,
    ask1,
    ask2,
    attempts,
    chat_body,
    compact,
    good,
    jev_body,
    make_access,
    make_call,
    ok,
    reserve_for,
    snapshot,
)

from recon import models, store

PLENTY = 10**12
LIMITS = ("budget", "case", "client_day")
all_limits = pytest.mark.parametrize("limit", LIMITS)


def test_prices_have_one_owner(engine: sa.Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    assert models.INPUT_ALLOWANCE_TOKENS == 500
    monkeypatch.setattr(models, "INPUT_ALLOWANCE_TOKENS", 700)
    monkeypatch.setitem(models.SYSTEM1_PRICES, JEV, models.Price(input_nusd=1_000, output_nusd=0))
    provider = FakeProvider([good("typesafe")])
    ask1(make_access(engine, provider))
    (row,) = attempts(engine)
    assert row["reserve_nusd"] == (len(compact(provider.body())) + 700) * 1_000
    assert row["cost_nusd"] == 120 * 1_000


def test_the_reserve_counts_bytes_not_characters(engine: sa.Engine) -> None:
    """The worst case for this text: a token for each byte, and every output token used."""
    text = "Ελλιπής επιστροφή, λείπουν 40 €. 返金が不足しています。🧾" * 40
    messages = [*MESSAGES, {"role": "user", "content": text}]
    prompt_tokens = len(text.encode())
    cost = prompt_tokens * 100 + MAX_TOKENS * 500
    provider = FakeProvider(
        [
            ok(
                chat_body(
                    prompt_tokens=prompt_tokens, completion_tokens=MAX_TOKENS, cost=cost / 10**9
                )
            )
        ]
    )
    ask2(make_access(engine, provider), messages=messages, tools=[TOOL])
    (row,) = attempts(engine)
    assert row["reserve_nusd"] == reserve_for("openrouter", provider.body())
    assert row["cost_nusd"] == cost <= row["reserve_nusd"]
    characters = len(compact(provider.body()).decode())
    assert (characters + 500) * 100 + MAX_TOKENS * 500 < cost  # characters would be too few


def test_the_documented_jev_request_fits_its_reserve(engine: sa.Engine) -> None:
    """The example of https://docs.typesafe.ai/primitives/choice.md, which reports 357 tokens."""
    from typesafe_sdk import Choice

    answer = {
        "type": "choice",
        "choice": "returns",
        "confidence": 1.0,
        "probabilities": {"returns": 1.0, "shipping": 0.0, "billing": 0.0},
    }
    provider = FakeProvider([ok(jev_body({"department": answer}, input_tokens=357))])
    ask1(
        make_access(engine, provider),
        state="My running shoes arrived in the wrong size. Can I swap them for a size 10?",
        questions={
            "department": Choice(
                instructions="Which team should handle this?",
                criteria={
                    "returns": "Exchanges, wrong or damaged items",
                    "shipping": "Delivery status, delays, lost packages",
                    "billing": "Charges, invoices, payment problems",
                },
            )
        },
    )
    (row,) = attempts(engine)
    assert row["cost_nusd"] == 357 * 42 <= row["reserve_nusd"]
    size = len(compact(provider.body()))
    assert size - 357 < 5  # a slightly shorter request would cost more than its bytes
    assert row["reserve_nusd"] == (size + 500) * 42


def test_output_just_above_max_tokens_fits_the_reserve(engine: sa.Engine) -> None:
    """OpenRouter's documented case: `max_tokens` 300, 302 tokens out, 301 of them reasoning.

    From https://openrouter.ai/docs/guides/best-practices/reasoning-tokens.md. The input is taken at
    its worst, a token for each byte, so that it leaves no room for the two extra tokens.
    """

    def reply(request: httpx2.Request) -> httpx2.Response:
        prompt_tokens = len(compact(json.loads(request.content)))
        body = chat_body(
            answer_message(""),
            finish_reason="length",
            prompt_tokens=prompt_tokens,
            completion_tokens=302,
            cost=(prompt_tokens * 100 + 302 * 500) / 10**9,
        )
        body["usage"]["completion_tokens_details"] = {"reasoning_tokens": 301}
        return ok(body)

    provider = FakeProvider([reply])
    with pytest.raises(models.InvalidOutput):
        ask2(
            make_access(engine, provider), make_call(settings=snapshot(system2={"max_tokens": 300}))
        )
    (row,) = attempts(engine)
    size = len(compact(provider.body()))
    assert row["cost_nusd"] == size * 100 + 302 * 500 > size * 100 + 300 * 500
    assert row["reserve_nusd"] == (size + 500) * 100 + 300 * 500 >= row["cost_nusd"]


def limited(engine: sa.Engine, limit: str, maximum: int, provider: FakeProvider) -> Callable:
    """A System 1 call with one tight limit. It takes the workflow's number."""
    access = make_access(
        engine,
        provider,
        budget=lambda: maximum if limit == "budget" else PLENTY,
        client_daily_nusd=maximum if limit == "client_day" else PLENTY,
    )
    settings = snapshot(system2={"case_cost_nusd": maximum if limit == "case" else PLENTY})

    def run(number: int = 0) -> object:
        call = make_call(workflow_id=f"w-{number}", client_id="client-1", settings=settings)
        return ask1(access, call)

    return run


@pytest.fixture
def reserve(tmp_path: Path) -> int:
    """The reserve of the usual System 1 request, measured on its own database."""
    engine = store.make_engine(tmp_path / "probe.sqlite")
    store.init_db(engine)
    ask1(make_access(engine, FakeProvider([good("typesafe")])))
    (row,) = attempts(engine)
    engine.dispose()
    return row["reserve_nusd"]


SPENT = 1_000_000


@all_limits
def test_a_limit_can_be_reached(engine: sa.Engine, limit: str, reserve: int) -> None:
    add_attempt(engine, run_id="run-1", case_id="case-1", client_id="client-1", cost_nusd=SPENT)
    provider = FakeProvider([good("typesafe")])
    limited(engine, limit, SPENT + reserve, provider)()
    assert attempts(engine)[-1]["cost_nusd"] == SYSTEM1_COST


@all_limits
def test_a_limit_cannot_be_passed(engine: sa.Engine, limit: str, reserve: int) -> None:
    add_attempt(engine, run_id="run-1", case_id="case-1", client_id="client-1", cost_nusd=SPENT)
    before = attempts(engine)
    provider = FakeProvider()
    with pytest.raises(models.LimitExceeded) as caught:
        limited(engine, limit, SPENT + reserve - 1, provider)()
    assert caught.value.limit == limit
    assert caught.value.retryable is False
    assert provider.requests == []
    assert attempts(engine) == before


@pytest.mark.parametrize(
    ("change", "counted"),
    [
        ({"cost_nusd": 700, "reserve_nusd": 9_000}, 700),
        ({"cost_nusd": None, "reserve_nusd": 9_000, "status": "started"}, 9_000),
        ({"cost_nusd": None, "reserve_nusd": 9_000, "status": "failed"}, 9_000),
        ({"cost_nusd": 0, "reserve_nusd": 9_000, "status": "failed"}, 0),
        ({"cost_nusd": 700, "reserve_nusd": 9_000, "mode": "replay"}, 0),
        ({"cost_nusd": None, "reserve_nusd": 9_000, "mode": "replay"}, 0),
    ],
    ids=["paid", "started", "failed", "refused", "replayed", "replay-started"],
)
@all_limits
def test_what_counts(
    engine: sa.Engine, limit: str, reserve: int, change: dict[str, Any], counted: int
) -> None:
    add_attempt(engine, run_id="run-1", case_id="case-1", client_id="client-1", **change)
    provider = FakeProvider([good("typesafe")])
    if counted:
        with pytest.raises(models.LimitExceeded):
            limited(engine, limit, counted + reserve - 1, provider)()
    limited(engine, limit, counted + reserve, provider)()
    assert len(provider.requests) == 1


@pytest.mark.parametrize(
    ("limit", "other"),
    [
        ("case", {"case_id": "case-2"}),
        ("case", {"run_id": "run-2"}),
        ("client_day", {"client_id": "client-2"}),
        ("client_day", {"client_id": None}),
        ("client_day", {"started_at": 1_780_271_999_999}),  # the last millisecond of 31 May UTC
    ],
    ids=["other-case", "other-run", "other-client", "no-client", "yesterday"],
)
def test_what_a_limit_leaves_out(
    engine: sa.Engine, limit: str, other: dict[str, Any], reserve: int
) -> None:
    same = {"run_id": "run-1", "case_id": "case-1", "client_id": "client-1"}
    add_attempt(engine, **(same | {"cost_nusd": SPENT} | other))
    provider = FakeProvider([good("typesafe")])
    limited(engine, limit, reserve, provider)()
    assert len(provider.requests) == 1


def test_a_clients_day_starts_at_midnight_utc(engine: sa.Engine, reserve: int) -> None:
    add_attempt(engine, client_id="client-1", cost_nusd=1, started_at=1_780_272_000_000)
    with pytest.raises(models.LimitExceeded):
        limited(engine, "client_day", reserve, FakeProvider())()


def test_calls_without_a_case_or_a_client_have_only_the_budget(
    engine: sa.Engine, reserve: int
) -> None:
    access = make_access(
        engine, FakeProvider([good("typesafe")]), budget=lambda: reserve, client_daily_nusd=0
    )
    call = make_call(run_id=None, case_id=None, settings=snapshot(system2={"case_cost_nusd": 0}))
    ask1(access, call)
    assert len(attempts(engine)) == 1


def test_the_budget_is_read_for_every_call(engine: sa.Engine, reserve: int) -> None:
    budget = [0]
    provider = FakeProvider([good("typesafe")])
    access = make_access(engine, provider, budget=lambda: budget[0])
    with pytest.raises(models.LimitExceeded):
        ask1(access)
    budget[0] = reserve
    ask1(access)
    assert len(provider.requests) == 1


def test_the_real_cost_replaces_the_reserve(engine: sa.Engine, reserve: int) -> None:
    provider = FakeProvider([good("typesafe"), good("typesafe")])
    run = limited(engine, "budget", SYSTEM1_COST + reserve, provider)
    run(0)
    run(1)
    with pytest.raises(models.LimitExceeded):
        run(2)
    assert len(provider.requests) == 2


THREADS = 8
FITTING = 3
ROUNDS = 8


class Crowd:
    """Holds every request until each caller has either sent one or been refused."""

    def __init__(self) -> None:
        self.changed = Condition()
        self.sent = 0
        self.refused = 0

    def reply(self, _request: httpx2.Request) -> httpx2.Response:
        with self.changed:
            self.sent += 1
            self.changed.notify_all()
            self.changed.wait_for(lambda: self.sent + self.refused >= THREADS, timeout=20)
        return good("typesafe")

    def refuse(self) -> None:
        with self.changed:
            self.refused += 1
            self.changed.notify_all()


@all_limits
def test_parallel_callers_never_pass_a_limit_together(
    tmp_path: Path, limit: str, reserve: int
) -> None:
    maximum = FITTING * reserve + reserve - 1
    for round_number in range(ROUNDS):
        path = tmp_path / f"race-{round_number}.sqlite"
        store.init_db(store.make_engine(path))
        crowd = Crowd()
        barrier = Barrier(THREADS, timeout=20)

        def contend(
            number: int, path: Path = path, crowd: Crowd = crowd, barrier: Barrier = barrier
        ) -> str:
            engine = store.make_engine(path)
            run = limited(engine, limit, maximum, FakeProvider([crowd.reply]))
            barrier.wait()
            try:
                run(number)
            except models.LimitExceeded as error:
                crowd.refuse()
                return error.limit
            except BaseException:
                crowd.refuse()  # let the others finish, then fail
                raise
            finally:
                engine.dispose()
            return "sent"

        with ThreadPoolExecutor(THREADS) as pool:
            results = list(pool.map(contend, range(THREADS)))
        assert sorted(results) == sorted(["sent"] * FITTING + [limit] * (THREADS - FITTING))
        assert crowd.sent == FITTING
        engine = store.make_engine(path)
        saved = attempts(engine)
        engine.dispose()
        assert len(saved) == FITTING
        assert sum(row["reserve_nusd"] for row in saved) <= maximum
        assert {row["status"] for row in saved} == {"completed"}


def test_the_clock_decides_the_day(engine: sa.Engine, reserve: int) -> None:
    clock = Clock(START)
    provider = FakeProvider([good("typesafe"), good("typesafe")])
    access = make_access(engine, provider, clock=clock, client_daily_nusd=reserve)
    ask1(access, make_call(workflow_id="w-1", client_id="client-1"))
    with pytest.raises(models.LimitExceeded):
        ask1(access, make_call(workflow_id="w-2", client_id="client-1"))
    clock.now += 86_400
    ask1(access, make_call(workflow_id="w-2", client_id="client-1"))
    assert len(provider.requests) == 2
