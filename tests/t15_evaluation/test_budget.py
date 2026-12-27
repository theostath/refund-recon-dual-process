"""What an evaluation may cost, and that a refusal costs nothing (section 10, "Budget")."""

import sys
from collections.abc import Callable
from typing import Any, Literal

import pytest
import sqlalchemy as sa
from t15_cases import Item
from t15_results import FEE, LOW, OPEN
from t15_rows import SNAPSHOT, Flow, Offer, Rows
from t15_world import DOLLAR, OPENROUTER_KEY, TYPESAFE_KEY, Done, World, assert_private

from recon import store, worker
from recon.evaluate import allowance_nusd, estimate_nusd
from recon.models import choose_system2

HAIKU = "anthropic/claude-haiku-5.5"
SONNET = "anthropic/claude-sonnet-5.6"
ITEMS = tuple(Item(name, "short", LOW) for name in ("one", "two", "three"))


def write_development(world: World) -> None:
    """Mean costs: 20,000 for System 1, 150,000 for System 2, 120,000 for both, 1,000 for the
    baseline."""
    with world.writing() as session:
        rows = Rows(session, split="development")
        first, second, third = ITEMS
        # An unknown cost counts at its reserve: 10,000, 10,000 and 40,000.
        rows.run(
            "system1",
            0,
            [
                (first, Flow(s1=LOW)),
                (second, Flow(s1=LOW)),
                (third, Flow(s1=LOW, lost_nusd=30_000)),
            ],
        )
        twice = Flow(offers=(Offer(LOW, true_claim=False), Offer(LOW)))
        rows.run("system2", 0, [(first, Flow(offers=(Offer(LOW),))), (second, twice)])
        # A failure is cheap and says nothing about the cost of a case.
        rows.run("system2", 0, [(third, Flow(cause="system2_unavailable"))])
        asked = Flow(s1=FEE, reasons=("low_confidence",), offers=(Offer(LOW, 0.3), Offer(OPEN)))
        rows.run("both", 0, [(first, asked), (second, Flow(s1=LOW))])
        for item in ITEMS:
            rows.baseline(item, {LOW: 0.1, OPEN: 0.9})
        # Another model has other prices, and the test split is not development.
        other = Rows(
            session,
            split="development",
            manifest_hash="b" * 64,
            snapshot=choose_system2(SNAPSHOT, SONNET),
            ask_cost=9_000_000,
        )
        other.run("system2", 0, [(first, Flow(offers=(Offer(LOW),)))])
        Rows(session, ask_cost=8_000_000).run("system2", 0, [(first, Flow(offers=(Offer(LOW),)))])


@pytest.mark.parametrize(
    ("counts", "model", "expected"),
    [
        ({"system1": 3}, HAIKU, 60_000),
        ({"system2": 2}, HAIKU, 300_000),
        ({"both": 1}, HAIKU, 120_000),
        ({"baseline": 50}, HAIKU, 50_000),
        ({"system1": 150, "system2": 150, "both": 150, "baseline": 50}, HAIKU, 43_550_000),
        ({"system2": 1}, SONNET, 9_000_000),
        ({"system1": 0, "both": 0}, HAIKU, 0),
        ({}, HAIKU, 0),
        ({"both": 1}, SONNET, None),  # nobody knows
        ({"system1": 1, "system2": 1}, "openai/gpt-6.1-terra", None),
    ],
)
def test_the_estimate_is_the_mean_of_development(
    world: World, counts: dict[str, int], model: str, expected: int | None
) -> None:
    """`both`: 230,000 and 10,000 make 120,000 a case."""
    write_development(world)
    with store.read_session(world.engine()) as session:
        assert estimate_nusd(session, counts=counts, model=model, effort="low") == expected
        if expected and "baseline" not in counts:  # which does not use System 2
            assert estimate_nusd(session, counts=counts, model=model, effort="high") is None


def test_the_estimate_is_rounded_up(world: World) -> None:
    with world.writing() as session:
        rows = Rows(session, split="development")
        flows = [(i, Flow(s1=LOW, lost_nusd=n)) for n, i in zip((0, 1, 1), ITEMS, strict=True)]
        rows.run("system1", 0, flows)
        found = estimate_nusd(session, counts={"system1": 1}, model=HAIKU, effort="low")

    assert found == 10_001


@pytest.mark.parametrize(
    ("split", "maximum", "spent", "on_test", "expected"),
    [
        ("test", 1.0, 0.0, 0.0, 1.0),
        ("test", 1.0, 4.5, 0.0, 0.5),  # 5 in all
        ("test", 1.0, 5.0, 3.0, 0.0),
        ("test", 1.0, 6.0, 3.0, 0.0),
        ("development", 1.0, 0.5, 0.0, 1.0),
        ("development", 1.0, 1.5, 0.0, 0.5),  # 2 for development
        ("development", 1.0, 2.5, 1.0, 0.5),  # what the test split cost is not in the 2
        ("development", 1.0, 4.8, 3.5, 0.2),  # but it is in the 5
        ("development", 1.0, 2.0, 0.0, 0.0),
    ],
)
def test_what_a_command_may_spend(
    split: Literal["development", "test"],
    maximum: float,
    spent: float,
    on_test: float,
    expected: float,
) -> None:
    found = allowance_nusd(
        split,
        budget_nusd=5 * DOLLAR,
        max_nusd=int(maximum * DOLLAR),
        spent_nusd=int(spent * DOLLAR),
        spent_on_test_nusd=int(on_test * DOLLAR),
    )

    assert found == pytest.approx(expected * DOLLAR, abs=1)


# The command


RUN = ("run", "--split", "development")


@pytest.fixture
def known(worlds: Callable[..., World]) -> World:
    """Development ran once, so that a run of the same cases under new settings has an estimate."""
    world = worlds(development=ITEMS, test=(Item("hidden", "short", LOW),))
    write_development(world)
    return world


def assert_nothing_happened(world: World, done: Done, code: int, *words: str) -> None:
    """Exit code and words are right, and neither a run nor an attempt was saved."""
    assert done.code == code, done
    for word in words:
        assert word in done.out + done.err, done
    assert len(world.rows(store.runs)) == 6
    assert not [row for row in world.rows(store.audit) if row["action"] == "evaluation.start"]
    assert_private(done.out + done.err)


@pytest.mark.parametrize("first", [RUN, RUN[1:], ("estimate", *RUN[1:])])
def test_without_the_word_live_there_is_only_an_estimate(
    known: World, first: tuple[str, ...]
) -> None:
    """Three cases three times: 180,000, 1,350,000 and 1,080,000, and 3,000 for the baseline."""
    done = known.eval(*first, "--repeats", "3")

    assert_nothing_happened(known, done, 0, "$0.002613", "--live", "--max-usd")
    assert done.err == ""


def test_arms_repeats_and_cases_make_it_smaller(known: World) -> None:
    done = known.eval(*RUN, "--arms", "system1,both", "--repeats", "2", "--cases", "2")

    assert_nothing_happened(known, done, 0, "$0.000560")  # 4 of 20,000 and 4 of 120,000


def test_an_unknown_cost_is_said_and_not_called_zero(known: World) -> None:
    done = known.eval(*RUN, "--model", "openai/gpt-6.1-terra", "--arms", "system2")

    assert_nothing_happened(known, done, 0, "no estimate")
    assert "$0.00" not in done.out


def test_without_databases_an_estimate_makes_none(worlds: Callable[..., World]) -> None:
    world = worlds(development=ITEMS)

    done = world.eval(*RUN)

    assert done.code == 0, done.err
    assert not world.var.exists()


@pytest.mark.parametrize(
    "options",
    [
        ("--live",),
        ("--live", "--max-usd", "0"),
        ("--live", "--max-usd", "-1"),
        ("--live", "--max-usd", "nan"),
        ("--live", "--max-usd", "inf"),
        ("--live", "--max-usd", "much"),
        ("--max-usd", "1", "--arms", "system3"),
        ("--max-usd", "1", "--repeats", "0"),
        ("--max-usd", "1", "--cases", "0"),
        ("--max-usd", "1", "--split", "clear"),
        ("--model", "anthropic/claude-nobody"),
        ("--effort", "extreme"),
    ],
)
def test_live_calls_need_a_maximum_and_sensible_options(
    known: World, options: tuple[str, ...]
) -> None:
    assert_nothing_happened(known, known.eval(*RUN, *options), 2)


# 2,613,000 for three repeats, as above.
LIVE = (*RUN, "--repeats", "3", "--live", "--max-usd")


def test_a_run_that_does_not_fit_its_maximum_is_refused(known: World) -> None:
    done = known.eval(*LIVE, "0.002612")

    assert_nothing_happened(known, done, 1, "$0.002613", "$0.002612")
    assert done.err.startswith("recon: ") and done.err.count("\n") == 1


def test_a_run_that_does_not_fit_what_is_left_is_refused(known: World) -> None:
    """The budget covers every database: that of the console, and those of live demos."""
    known.spend(DOLLAR, path=known.var / "application.sqlite")
    known.spend(None, path=known.var / "demo" / "x" / "application.sqlite", reserve=DOLLAR)

    assert_nothing_happened(known, known.eval(*LIVE, "1"), 1, "$2")


def test_the_budget_of_the_settings_applies_too(known: World) -> None:
    done = known.eval(*LIVE, "1", BUDGET_USD="0.001")

    assert_nothing_happened(known, done, 1)


# Room for the calls that run at once

AT_ONCE = 10  # worked out by hand below; the program must take the worker's own number
SYSTEM2_LIVE = (*RUN, "--arms", "system2", "--repeats", "3", "--live", "--max-usd")


def write_reserves(world: World, ask_cost: int = 100_000) -> None:
    """Haiku reserved 4,000,000 at most for a call in development. All else reserved more."""
    with world.writing() as session:
        good, failed = Flow(offers=(Offer(LOW),)), Flow(tool_turns=1, cause="budget")
        one = ITEMS[0]

        def rows(prefix: str, **options: Any) -> Rows:  # noqa: ANN401 - those of `Rows`
            return Rows(session, prefix=prefix, ask_cost=ask_cost, **options)

        development: Any = {"split": "development"}
        rows("usual", **development, ask_reserve=3_000_000).run("system2", 0, [(one, good)])
        # The largest call counts, whatever became of its case-run, and under any manifest.
        rows("largest", **development, manifest_hash="b" * 64, ask_reserve=4_000_000).run(
            "system2", 0, [(one, failed)]
        )
        sonnet = choose_system2(SNAPSHOT, SONNET)
        rows("sonnet", **development, snapshot=sonnet, ask_reserve=9_000_000).run(
            "system2", 0, [(one, good)]
        )
        rows("test", ask_reserve=8_000_000).run("system2", 0, [(one, good)])
        rows("jev", **development).run("system1", 0, [(one, Flow(s1=LOW))])  # 5,000,000
        replay = rows("replay", **development, ask_reserve=7_000_000)
        run_id = replay.run("system2", 1, [(one, good)])
        session.execute(
            sa.update(store.attempts)
            .where(store.attempts.c.run_id == run_id)
            .values(mode="replay", cost_nusd=0)
        )
        # It says what a call may cost, and nothing about the cost of a case.
        session.execute(
            sa.update(store.cases).where(store.cases.c.run_id == run_id).values(state="cancelled")
        )


@pytest.fixture
def reserved(worlds: Callable[..., World]) -> World:
    """Three cases, nine case-runs of System 2: 900,000. Ten calls at 4,000,000: 40,000,000."""
    world = worlds(development=ITEMS)
    write_reserves(world)
    return world


def refused(world: World, *arguments: str) -> str:
    """The one line of a refusal that changed nothing."""
    before = [world.rows(table) for table in (store.runs, store.attempts, store.audit)]
    done = world.eval(*arguments)
    assert done.code == 1, done
    assert done.err.startswith("recon: ") and done.err.count("\n") == 1, done.err
    assert before == [world.rows(table) for table in (store.runs, store.attempts, store.audit)]
    return done.err


def test_a_run_needs_room_for_the_calls_that_run_at_once(reserved: World) -> None:
    """The refusal names the least maximum that would do."""
    assert "0.0409" in refused(reserved, *SYSTEM2_LIVE, "0.040899")
    assert "0.0409" in refused(reserved, *SYSTEM2_LIVE, "0.0009")  # what is estimated alone


def test_the_least_maximum_is_enough(reserved: World) -> None:
    reserved.goes_on(*SYSTEM2_LIVE, "0.0409")


def test_the_least_maximum_is_rounded_up(worlds: Callable[..., World]) -> None:
    """Nine times 100,001 and 40,000,000 are $0.040900009, and six decimals are shown."""
    world = worlds(development=ITEMS)
    write_reserves(world, ask_cost=100_001)

    assert "0.040901" in refused(world, *SYSTEM2_LIVE, "0.0409")
    world.goes_on(*SYSTEM2_LIVE, "0.040901")


def test_the_room_is_also_needed_in_what_is_left(reserved: World) -> None:
    """The evaluation spent little, and the console all but 4 cents of the 2 for development."""
    reserved.spend(2 * DOLLAR - 40_000_000, path=reserved.var / "application.sqlite")

    refused(reserved, *SYSTEM2_LIVE, "1")


def test_the_room_follows_the_workers_own_number(
    reserved: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With 3 cases at once: 900,000 and 12,000,000."""
    assert worker._CASES_AT_ONCE == AT_ONCE
    for name, module in list(sys.modules.items()):
        if name.startswith("recon.") and hasattr(module, "_CASES_AT_ONCE"):
            monkeypatch.setattr(module, "_CASES_AT_ONCE", 3)

    assert "0.0129" in refused(reserved, *SYSTEM2_LIVE, "0.012899")
    reserved.goes_on(*SYSTEM2_LIVE, "0.0129")


def test_the_first_run_of_a_model_goes_on_with_a_warning(worlds: Callable[..., World]) -> None:
    """Nobody knows yet what its calls reserve. Only Sonnet was asked, and Haiku for the test."""
    world = worlds(development=ITEMS)
    with world.writing() as session:
        flows = [(ITEMS[0], Flow(offers=(Offer(LOW),)))]
        sonnet = choose_system2(SNAPSHOT, SONNET)
        Rows(session, split="development", snapshot=sonnet).run("system2", 0, flows)
        Rows(session).run("system2", 0, flows)

    done = world.goes_on(*SYSTEM2_LIVE, "0.001")

    text = " ".join(done.out.split())
    assert "--max-usd" in text or "maximum" in text
    assert "twice" in text


@pytest.mark.parametrize(
    ("missing", "names"),
    [
        ("TYPESAFE_API_KEY", ("TYPESAFE_API_KEY",)),
        ("OPENROUTER_API_KEY", ("OPENROUTER_API_KEY",)),
    ],
)
def test_live_needs_both_keys(known: World, missing: str, names: tuple[str, ...]) -> None:
    done = known.eval(*LIVE, "1", **{missing: ""})

    assert_nothing_happened(known, done, 1, *names)


def test_replay_and_live_exclude_each_other(known: World) -> None:
    done = known.eval(*LIVE, "1", MODEL_MODE="replay")

    assert_nothing_happened(known, done, 1, "MODEL_MODE")


def test_no_output_has_a_key(known: World) -> None:
    for done in (known.eval(*RUN), known.eval(*LIVE, "0.000001"), known.eval("--help")):
        assert TYPESAFE_KEY not in done.out + done.err
        assert OPENROUTER_KEY not in done.out + done.err


def test_the_help_says_that_live_costs_money(known: World) -> None:
    done = known.run("eval", "--help")

    assert done.code == 0
    text = " ".join(done.out.split())
    assert "costs money" in text
    for option in ("--live", "--max-usd", "--split", "--arms", "--repeats", "--cases"):
        assert option in text
