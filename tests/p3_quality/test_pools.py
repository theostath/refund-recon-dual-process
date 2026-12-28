"""Which calls and case-runs a figure is about (D-13 to D-15, D-19 and D-26)."""

from typing import Any

import pytest
import sqlalchemy as sa
from p3_support import (
    GPT,
    HAIKU,
    JEV,
    MISTRAL,
    SONNET,
    A,
    B,
    C,
    D,
    add_call,
    calls_of,
    cases_of,
    drop_call_times,
    evaluation,
    exactly,
    latency,
    or_more,
    part,
    quality,
    time_case,
)
from t15_cases import Item
from t15_results import FEE, LOW, UNSURE
from t15_rows import SNAPSHOT, Flow, Offer
from t15_world import World

from recon import store
from recon.evaluation_base import EvaluationError

ONE, TWO, THREE = (Item(name, "short", LOW) for name in ("one", "two", "three"))

# Calls


def test_models_and_purposes_are_apart(world: World) -> None:
    """Four evaluations, one for each System 2 model, and Jev with each of its purposes."""
    with world.trying() as session:
        for number, (manifest, model, ms) in enumerate(
            ((A, HAIKU, 1_000), (B, MISTRAL, 2_000), (C, GPT, 3_000), (D, SONNET, 4_000))
        ):
            rows = evaluation(session, manifest, model=model, number=10 * number)
            run = rows.run("both", 0, [])
            add_call(session, run, ms, model=model, purpose="system2")
            for extra, purpose in enumerate(("system1", "screen", "check"), start=1):
                add_call(session, run, ms + extra, purpose=purpose)
            question = f"baseline:{manifest}:case-x"
            add_call(session, None, ms + 9, purpose="baseline", workflow_id=question)

        found = latency(session)

    assert [part(entry, "manifest_hash", "model", "effort") for entry in found] == [
        (D, SONNET, "low"),
        (C, GPT, "low"),
        (B, MISTRAL, "low"),
        (A, HAIKU, "low"),
    ]
    for entry, ms in zip(found, (4_000, 3_000, 2_000, 1_000), strict=True):
        assert [part(row, "model", "purpose", "calls", "p50") for row in entry["calls"]] == sorted(
            [
                (entry["model"], "system2", 1, exactly(ms)),
                (JEV, "system1", 1, exactly(ms + 1)),
                (JEV, "screen", 1, exactly(ms + 2)),
                (JEV, "check", 1, exactly(ms + 3)),
                (JEV, "baseline", 1, exactly(ms + 9)),
            ],
            key=lambda row: row[:2],
        )


def test_a_row_has_everything(world: World) -> None:
    """20 ranked calls of 7 cases, and each kind of call that is not ranked."""
    with world.trying() as session:
        rows = evaluation(session, effort="high")
        run, again = rows.run("system2", 0, []), rows.run("system2", 1, [])
        ask: dict[str, Any] = {"model": HAIKU, "purpose": "system2"}
        for n in range(1, 20):
            add_call(session, run if n % 2 else again, 100 * n, case_id=f"case-{n % 7}", **ask)
        add_call(session, run, 60_003, "timeout", case_id="case-1", **ask)
        for ms, outcome in ((5, "http_error"), (90_000, "http_error"), (7, "no_answer")):
            add_call(session, run, ms, outcome, case_id="case-failed", **ask)
        add_call(session, again, 8, "broken_answer", case_id="case-failed", **ask)
        for n in range(3):
            add_call(session, run, status="started", finished_at=None, case_id=f"case-k{n}", **ask)
        add_call(session, run, case_id="case-old", **ask)
        add_call(session, run, status="failed", case_id="case-old", **ask)
        add_call(session, run, mode="replay", case_id="case-replay", **ask)

        (entry,) = latency(session)

    assert part(entry, "split", "manifest_hash", "model", "effort", "runs", "limit_ms") == (
        "development",
        A,
        HAIKU,
        "high",
        2,
        60_000,
    )
    assert entry["calls"] == [
        {
            "model": HAIKU,
            "purpose": "system2",
            "calls": 20,
            "cases": 7,
            "at_once": 1,
            "p50": exactly(1_000),
            "p95": exactly(1_900),
            "p95_upper": None,
            "p99": None,
            "p99_upper": None,
            "slowest": or_more(),
            "timeouts": 1,
            "failures": {"http_error": 2, "broken_answer": 1, "no_answer": 1},
            "interrupted": 3,
            "without_time": 2,
        }
    ]


def test_the_limit_is_that_of_the_run(world: World) -> None:
    with world.trying() as session:
        rows = evaluation(session)
        limits = SNAPSHOT.limits.model_copy(update={"call_timeout_seconds": 10})
        rows.snapshot = SNAPSHOT.model_copy(update={"limits": limits})
        add_call(session, rows.run("system1", 0, []), 10_400, "timeout")

        (entry,) = latency(session)

    assert entry["limit_ms"] == 10_000
    assert entry["calls"][0]["slowest"] == or_more(10_000)


def test_how_many_ran_at_once(world: World) -> None:
    """In progress: 0-10, 5-15, 9-12 and 12-20. At 9 there are three; at 12 one ends and one starts.

    Another purpose, and a killed call without an end, are not counted with them.
    """
    with world.trying() as session:
        run = evaluation(session).run("both", 0, [])
        for start, end in ((5, 15), (0, 10), (12, 20), (9, 12)):
            add_call(session, run, 1, started_at=start, finished_at=end)
        for _ in range(5):
            add_call(session, run, 1, purpose="check", started_at=0, finished_at=20)
        add_call(session, run, status="started", started_at=0, finished_at=None)

        (entry,) = latency(session)

    rows = calls_of(entry)
    assert (rows[JEV, "system1"]["at_once"], rows[JEV, "check"]["at_once"]) == (3, 5)


def test_one_after_the_other_is_one_at_once(world: World) -> None:
    with world.trying() as session:
        run = evaluation(session).run("system1", 0, [])
        for start in (0, 10, 20):
            add_call(session, run, 1, started_at=start, finished_at=start + 10)

        (entry,) = latency(session)

    assert entry["calls"][0]["at_once"] == 1


def test_calls_from_before_the_table_have_no_time(world: World) -> None:
    """The report reads an old database as it is; only `init_db` adds the table."""
    with world.trying() as session:
        run = evaluation(session).run("system1", 0, [(ONE, Flow(s1=LOW))])
        add_call(session, run, case_id=ONE.id)
        add_call(session, run, status="started", finished_at=None, case_id=ONE.id)
        drop_call_times(session)

        (entry,) = latency(session)
        assert not sa.inspect(session.connection()).has_table("call_times")

    (row,) = entry["calls"]
    assert part(row, "calls", "cases", "without_time", "interrupted") == (0, 0, 2, 1)
    assert part(row, "p50", "p95", "p99", "slowest") == (None,) * 4
    assert part(cases_of(entry)["system1"], "case_runs", "without_time") == (0, 1)


# What is pooled


def test_arms_and_repeats_are_pooled_and_other_prompts_are_not(world: World) -> None:
    """Pooled over both manifests there would be 20 calls, and a p95."""
    with world.trying() as session:
        for number, (manifest, ms) in enumerate(((A, 100), (B, 900))):
            rows = evaluation(session, manifest, number=10 * number)
            for repeat in range(5):
                add_call(session, rows.run("system1", repeat, []), ms)
                add_call(session, rows.run("both", repeat, []), ms)

        found = latency(session)

    assert [entry["manifest_hash"] for entry in found] == [B, A]
    for entry, ms in zip(found, (900, 100), strict=True):
        assert entry["runs"] == 10
        (row,) = entry["calls"]
        assert part(row, "calls", "p50", "p95", "slowest") == (10, exactly(ms), None, exactly(ms))


def test_the_splits_are_apart_even_with_one_manifest(world: World) -> None:
    """The baseline has no run, so its questions go by the split that their case ran in."""
    with world.trying() as session:
        for number, (split, item, ms) in enumerate((("development", ONE, 100), ("test", TWO, 200))):
            rows = evaluation(session, split=split, number=10 * number)
            run = rows.run("system1", 0, [(item, Flow(s1=LOW))])
            time_case(session, run, item.id, [ms])
            asked = {"case_id": item.id, "workflow_id": f"baseline:{A}:{item.id}"}
            add_call(session, None, ms + 1, purpose="baseline", **asked)

        found = {entry["split"]: entry for entry in latency(session)}

    assert set(found) == {"development", "test"}
    for split, ms in (("development", 100), ("test", 200)):
        calls = calls_of(found[split])
        for purpose, time in (("system1", ms), ("baseline", ms + 1)):
            assert part(calls[JEV, purpose], "calls", "slowest") == (1, exactly(time))


def test_a_question_about_a_case_that_did_not_run_is_not_called_development(world: World) -> None:
    """After the freeze the baseline can be asked about the test split before its arms run."""
    with world.trying() as session:
        run = evaluation(session, split="development").run("system1", 0, [(ONE, Flow(s1=LOW))])
        time_case(session, run, ONE.id, [100])
        for item, ms in ((ONE, 101), (TWO, 201)):
            asked = {"case_id": item.id, "workflow_id": f"baseline:{A}:{item.id}"}
            add_call(session, None, ms, purpose="baseline", **asked)

        (found,) = latency(session)

    assert found["split"] == "development"
    assert part(calls_of(found)[JEV, "baseline"], "calls", "slowest") == (1, exactly(101))


def test_the_newest_evaluation_is_the_one_that_ran_last(world: World) -> None:
    """A is older, but went on after B."""
    with world.trying() as session:
        for manifest, number in ((A, 0), (B, 10), (A, 20)):
            rows = evaluation(session, manifest, number=number)
            add_call(session, rows.run("system1", 0, []), 1)

        found = latency(session)

    assert [part(entry, "manifest_hash", "runs") for entry in found] == [(A, 2), (B, 1)]


def test_only_live_calls_of_evaluations_count(world: World) -> None:
    with world.trying() as session:
        rows = evaluation(session)
        full, replayed = rows.run("both", 0, []), rows.run("both", 1, [])
        session.execute(
            sa.update(store.runs)
            .where(store.runs.c.id == full)
            .values(kind="full", split=None, manifest_hash=None)
        )
        add_call(session, full, 100)
        add_call(session, None, 100, workflow_id="something else")
        add_call(session, replayed, mode="replay")
        with pytest.raises(EvaluationError):
            quality(session)

        add_call(session, evaluation(session, B, number=10).run("system1", 0, []), 300)
        (entry,) = latency(session)

    assert entry["manifest_hash"] == B
    assert [row["calls"] for row in entry["calls"]] == [1]


# Case-runs

SURE = Flow(s1=LOW)  # one call
ALONE = Flow(offers=(Offer(LOW),))  # one call of System 2
ASKED = Flow(s1=FEE, reasons=UNSURE, offers=(Offer(LOW),))  # system1, system2, check
RETRIED = Flow(s1=FEE, reasons=UNSURE, offers=(Offer(LOW),), lost_ask_nusd=1)  # system2 twice
# system1, system2, screen
FAILED = Flow(s1=FEE, reasons=UNSURE, tool_turns=1, cause="system2_unavailable")
GIVEN_UP = Flow(s1=FEE, reasons=UNSURE, tool_turns=1, cause="tool_violations")
OPEN = Flow(s1=FEE, unfinished=True)


def test_the_time_of_a_case_is_the_sum_of_its_calls(world: World) -> None:
    """Both: 1,000 + 4,000 + 500 = 5,500, with the timeout 1 + 60,002 + 3 + 4 = 60,010, without a
    proposal 10 + 20 + 30 = 60, and once more 100. System 1 alone: 700."""
    with world.trying() as session:
        rows = evaluation(session)
        both = rows.run("both", 0, [(ONE, ASKED), (TWO, RETRIED), (THREE, GIVEN_UP)])
        time_case(session, both, ONE.id, [1_000, 4_000, 500])
        time_case(session, both, TWO.id, [1, (60_002, "timeout"), 3, 4])
        time_case(session, both, THREE.id, [10, 20, 30])
        time_case(session, rows.run("both", 1, [(ONE, SURE)]), ONE.id, [100])
        time_case(session, rows.run("system1", 0, [(ONE, SURE)]), ONE.id, [700])

        (entry,) = latency(session)

    assert [row["arm"] for row in entry["cases"]] == ["system1", "both"]
    arms = cases_of(entry)
    assert part(arms["system1"], "case_runs", "cases", "p50") == (1, 1, exactly(700))
    # 60, 100, 5,500 and 60,010; p50 is the second. The case waited that long and no longer.
    assert arms["both"] == {
        "arm": "both",
        "case_runs": 4,
        "cases": 3,
        "at_once": 4,
        "p50": exactly(100),
        "p95": None,
        "p95_upper": None,
        "p99": None,
        "p99_upper": None,
        "slowest": exactly(60_010),
        "invalid": 0,
        "unfinished": 0,
        "without_time": 0,
    }


def test_a_failed_call_is_part_of_its_case(world: World) -> None:
    with world.trying() as session:
        run = evaluation(session).run("both", 0, [(ONE, RETRIED)])
        time_case(session, run, ONE.id, [100, (40, "http_error"), 2_000, 300])

        (entry,) = latency(session)

    assert cases_of(entry)["both"]["slowest"] == exactly(2_440)
    assert calls_of(entry)[HAIKU, "system2"]["calls"] == 1


def test_case_runs_that_are_not_ranked(world: World) -> None:
    """ONE failed and ran again. TWO is still open. THREE has a call of which nothing is known."""
    with world.trying() as session:
        rows = evaluation(session)
        run = rows.run("both", 0, [(ONE, FAILED), (TWO, OPEN), (THREE, RETRIED)])
        time_case(session, run, ONE.id, [50, (60_000, "timeout"), 50])
        time_case(session, run, TWO.id, [40])
        time_case(session, run, THREE.id, [30, None, 2_000, 30])
        time_case(session, rows.run("both", 0, [(ONE, SURE)]), ONE.id, [900])

        (entry,) = latency(session)

    row = cases_of(entry)["both"]
    assert part(row, "case_runs", "cases", "slowest") == (1, 1, exactly(900))
    assert part(row, "invalid", "unfinished", "without_time") == (1, 1, 1)
    # Their calls are calls like all others.
    calls = calls_of(entry)
    assert calls[JEV, "system1"]["calls"] == 4
    assert part(calls[HAIKU, "system2"], "calls", "timeouts", "without_time") == (2, 1, 1)


def test_a_case_run_that_asked_nobody_has_no_time(world: World) -> None:
    """For example over the input limit: 0 ms would make the arm look fast."""
    with world.trying() as session:
        rows = evaluation(session)
        run = rows.run("system2", 0, [(ONE, Flow(cause="input_limit")), (TWO, ALONE)])
        time_case(session, run, TWO.id, [800])

        (entry,) = latency(session)

    row = cases_of(entry)["system2"]
    assert part(row, "case_runs", "p50", "without_time") == (1, exactly(800), 1)


def test_case_runs_at_once(world: World) -> None:
    """ONE is 0-30 with pauses in it, TWO is 10-20 inside one of them, and THREE is 30-40."""
    spans = {ONE: ((0, 5), (6, 7), (25, 30)), TWO: ((10, 20),), THREE: ((30, 40),)}
    columns = store.attempts.c
    with world.trying() as session:
        flows = [(ONE, ASKED), (TWO, SURE), (THREE, SURE)]
        run = evaluation(session).run("both", 0, flows)
        for item, times in spans.items():
            time_case(session, run, item.id, [1] * len(times))
            mine = sa.select(columns.id).where(columns.case_id == item.id)
            ids = session.scalars(mine.order_by(sa.text("rowid"))).all()
            for attempt_id, (start, end) in zip(ids, times, strict=True):
                session.execute(
                    sa.update(store.attempts)
                    .where(columns.id == attempt_id)
                    .values(started_at=start, finished_at=end)
                )

        (entry,) = latency(session)

    assert cases_of(entry)["both"]["at_once"] == 2


def test_enough_case_runs_have_a_p95(world: World) -> None:
    items = [Item(f"n{n}", "short", LOW) for n in range(1, 21)]
    with world.trying() as session:
        run = evaluation(session).run("system1", 0, [(item, SURE) for item in items])
        for n, item in enumerate(items, start=1):
            time_case(session, run, item.id, [n])

        (entry,) = latency(session)

    row = cases_of(entry)["system1"]
    assert part(row, "cases", "p50", "p95", "p99") == (20, exactly(10), exactly(19), None)


def test_the_judge_changes_no_other_row(world: World) -> None:
    """D-19: it has no run. Even if one gets in by mistake, no case becomes slower."""
    with world.trying() as session:
        run = evaluation(session).run("both", 0, [(ONE, ASKED)])
        time_case(session, run, ONE.id, [1_000, 4_000, 500])
        (before,) = latency(session)
        judge: dict[str, Any] = {"purpose": "judge", "case_id": ONE.id}
        add_call(session, None, 9_000, workflow_id="judge:development:x", **judge)
        add_call(session, run, 9_000, **judge)
        add_call(session, run, **judge)

        entry = next(one for one in latency(session) if one["manifest_hash"] == A)

    assert before["cases"][0]["slowest"] == exactly(5_500)
    assert entry["cases"] == before["cases"]
    assert [row for row in entry["calls"] if row["purpose"] != "judge"] == before["calls"]
