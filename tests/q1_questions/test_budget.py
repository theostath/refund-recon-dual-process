"""Q4: questions have a budget of their own, and their failures pause nobody (D-9, D-10)."""

import threading
from pathlib import Path
from typing import Any

import pytest
from q1_support import DOLLAR, World
from t05_support import (
    FakeProvider,
    ask2,
    attempts,
    chat_body,
    good,
    make_access,
    make_call,
    ok,
    refusal,
    snapshot,
)

from recon import models
from recon.evaluation_base import DEVELOPMENT_NUSD, allowance_nusd, build_manifest, spent_everywhere

LIMIT = DOLLAR // 2
FROZEN_WITH_PROMPTS = ("check.py", "guardrails.py", "system1.py", "system2.py")


def about(number: int = 1, **changes: Any) -> models.Call:  # noqa: ANN401 - any field
    """The call of a question, which has no run and no case."""
    return make_call(
        **{
            "workflow_id": f"question:{number}",
            "purpose": "question",
            "run_id": None,
            "case_id": None,
        }
        | changes
    )


def spend(world: World, purpose: str = "question", **columns: Any) -> None:  # noqa: ANN401
    """Save what an earlier call cost."""
    number = len(world.rows("attempts"))
    world.add_attempt(f"earlier:{number}", purpose=purpose, status="completed", **columns)


def reserve(world: World) -> int:
    """What the usual request of a question reserves."""
    ask2(make_access(world.engine, FakeProvider([good("system2")])), about(0))
    found: int = world.rows("attempts", workflow_id="question:0")[0]["reserve_nusd"]
    forget(world, "question:0")
    return found


def forget(world: World, workflow_id: str) -> None:
    """Delete the only attempt of this workflow, and its time."""
    (row,) = world.rows("attempts", workflow_id=workflow_id)
    with world.engine.begin() as connection:
        for table, column in (("call_times", "attempt_id"), ("attempts", "id")):
            connection.exec_driver_sql(
                f"DELETE FROM {table} WHERE {column} = ?",  # noqa: S608 - our own names
                (row["id"],),
            )


@pytest.mark.parametrize(
    "columns",
    [{"cost_nusd": LIMIT, "reserve_nusd": 1}, {"cost_nusd": None, "reserve_nusd": LIMIT}],
    ids=["known", "unknown, at its reserve"],
)
def test_a_question_over_the_limit_is_refused_while_a_case_goes_through(
    world: World, columns: dict[str, Any]
) -> None:
    spend(world, **columns)
    provider = FakeProvider([good("system2")])
    access = make_access(world.engine, provider)

    with pytest.raises(models.LimitExceeded) as caught:
        ask2(access, about())
    assert caught.value.limit == "questions"
    assert provider.requests == []
    assert world.rows("attempts", workflow_id="question:1") == []

    ask2(access, make_call())
    assert len(provider.requests) == 1


def test_the_reserve_must_fit_to_the_last_billionth(world: World) -> None:
    needed = reserve(world)
    spend(world, cost_nusd=LIMIT - needed)
    provider = FakeProvider([good("system2")])

    ask2(make_access(world.engine, provider), about(1))
    spend(world, cost_nusd=1)
    forget(world, "question:1")

    with pytest.raises(models.LimitExceeded, match="questions"):
        ask2(make_access(world.engine, FakeProvider()), about(2))


def test_the_limit_can_be_set(world: World) -> None:
    provider = FakeProvider([good("system2")])

    with pytest.raises(models.LimitExceeded, match="questions"):
        ask2(make_access(world.engine, provider, questions_nusd=1), about())

    assert provider.requests == []


@pytest.mark.parametrize(
    ("purpose", "mode"), [("final", "live"), ("question_eval", "live"), ("question", "replay")]
)
def test_only_live_questions_use_it_up(world: World, purpose: str, mode: str) -> None:
    spend(world, purpose, mode=mode, cost_nusd=2 * LIMIT)

    ask2(make_access(world.engine, FakeProvider([good("system2")])), about())


def test_the_whole_budget_holds_for_questions_too(world: World) -> None:
    spend(world, "final", cost_nusd=5 * DOLLAR)

    with pytest.raises(models.LimitExceeded) as caught:
        ask2(make_access(world.engine, FakeProvider()), about())

    assert caught.value.limit == "budget"


def test_of_two_questions_at_once_only_one_gets_the_last_money(world: World) -> None:
    """The limit is checked in the transaction that starts the call."""
    needed = reserve(world)
    spend(world, cost_nusd=LIMIT - needed)
    reply = ok(chat_body(cost=None))
    access = make_access(world.engine, FakeProvider([reply, reply]))
    together = threading.Barrier(2)
    found: list[str] = []

    def ask(number: int) -> None:
        """Ask at the same time as the other one."""
        together.wait(10)
        try:
            ask2(access, about(number))
            found.append("asked")
        except models.LimitExceeded as error:
            found.append(error.limit)

    threads = [threading.Thread(target=ask, args=(number,)) for number in (1, 2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)

    assert sorted(found) == ["asked", "questions"]


def test_failed_questions_pause_nobody(world: World) -> None:
    settings = snapshot(limits={"provider_failures": 2})
    provider = FakeProvider([*(refusal("system2", 503) for _ in range(4)), good("system2")])
    access = make_access(world.engine, provider)

    for number in range(4):
        with pytest.raises(models.ProviderError):
            ask2(access, about(number, settings=settings))
    ask2(access, make_call(settings=settings))

    assert len(provider.requests) == 5


def test_a_failed_question_between_two_failures_of_cases_does_not_count(world: World) -> None:
    settings = snapshot(limits={"provider_failures": 2})
    replies = [refusal("system2", 503), refusal("system2", 503), good("system2")]
    access = make_access(world.engine, FakeProvider(replies))

    with pytest.raises(models.ProviderError):
        ask2(access, make_call(settings=settings))
    with pytest.raises(models.ProviderError):
        ask2(access, about(settings=settings))

    ask2(access, make_call(case_id="case-2", workflow_id="case:run-1:case-2", settings=settings))


def test_a_paused_provider_gets_no_question(world: World) -> None:
    settings = snapshot(limits={"provider_failures": 1})
    provider = FakeProvider([refusal("system2", 503)])
    access = make_access(world.engine, provider)
    with pytest.raises(models.ProviderError):
        ask2(access, make_call(settings=settings))

    with pytest.raises(models.ProviderPaused):
        ask2(access, about(settings=settings))

    assert len(provider.requests) == 1
    assert len(attempts(world.engine)) == 1


def test_the_maximum_of_development_leaves_questions_out(world: World) -> None:
    """The evaluation of questions itself counts as development."""
    spend(world, cost_nusd=300)
    spend(world, cost_nusd=None, reserve_nusd=20)
    spend(world, "question_eval", cost_nusd=4_000)
    spend(world, "final", cost_nusd=50_000)

    total, apart = spent_everywhere(world.settings.data_dir)

    assert total.nusd == 54_320
    assert apart == 320
    left = allowance_nusd(
        "development",
        budget_nusd=5 * DOLLAR,
        max_nusd=5 * DOLLAR,
        spent_nusd=total.nusd,
        spent_on_test_nusd=apart,
    )
    assert left == DEVELOPMENT_NUSD - 54_000


def test_no_file_about_questions_is_frozen(world: World, tmp_path: Path) -> None:
    """D-22: they are no part of an investigation. A file that nobody has named is frozen."""
    source, data = tmp_path / "source", tmp_path / "cases"
    source.mkdir()
    data.mkdir()
    for name in (*FROZEN_WITH_PROMPTS, "questions.py", "evaluate_questions.py", "another.py"):
        (source / name).write_bytes(b"")

    found = build_manifest(world.settings.snapshot(), data_dir=data, source_dir=source)

    sources = {name for name in found["sources"] if name.endswith(".py")}
    assert sources == {*FROZEN_WITH_PROMPTS, "another.py"}
