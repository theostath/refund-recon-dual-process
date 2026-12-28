"""A whole small evaluation in real processes: development, a kill, a failure and the end.

`story` runs the commands once, in the order of a real evaluation, and keeps what was saved after
each. Four development cases run once and four test cases three times, in all three arms.
"""

import json
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

import pytest
from t15_fake import ASK_COST, BASELINE_RIGHT, DEVELOPMENT, JEV_COST, TEST
from t15_world import Done, World, assert_private, wait_until

from recon import store
from recon.telemetry import open_store, score_table

pytestmark = pytest.mark.integration

FINISHED = ("in_review", "closed_no_correction")
LIVE = ("--live", "--max-usd", "1")
ON_TEST = ("run", "--split", "test", "--repeats", "3", *LIVE)
Row = dict[str, Any]


@dataclass
class Moment:
    """What was there after a command."""

    done: Done | None
    runs: list[Row]
    cases: list[Row]
    attempts: dict[str, Row]
    log: list[Row]
    report: dict[str, Any] = field(default_factory=dict)

    def requests(self, purpose: str) -> Counter[str]:
        """How often the providers were asked about each case."""
        found = [row for row in self.log if row["what"] == "request"]
        return Counter(row["case"] for row in found if row["purpose"] == purpose)


@pytest.fixture(scope="module")
def story(tmp_path_factory: pytest.TempPathFactory) -> Iterator[dict[str, Moment]]:
    """Run every command, and keep what there was after each."""
    world = World(tmp_path_factory.mktemp("story"), development=DEVELOPMENT, test=TEST)
    seen = 0
    moments: dict[str, Moment] = {}

    def keep(name: str, done: Done | None, split: str) -> None:
        nonlocal seen
        log = world.log()
        moments[name] = Moment(
            done,
            world.rows(store.runs),
            world.rows(store.cases),
            {row["id"]: row for row in world.rows(store.attempts)},
            log[seen:],
        )
        seen = len(log)
        if done is not None:
            shown = world.eval("report", "--split", split, "--json")
            assert shown.code == 0, shown.err
            moments[name].report = json.loads(shown.out)

    try:
        first = world.start("run", "--split", "development", "--repeats", "1", *LIVE)
        keep("development", first.done(), "development")
        assert moments["development"].done.code == 0, moments["development"].done

        frozen = world.eval("freeze")
        assert frozen.code == 0, frozen.err
        world.commit()

        # `flaky` waits too, so that it is surely unfinished, and fails in the next command.
        killed = world.start(*ON_TEST, trouble={"killed/check": "hold", "flaky/system2": "hold"})
        wait_until(
            lambda: (
                sum(row.get("trouble") == "hold" for row in world.log()) == 2
                and any(
                    case["state"] in FINISHED
                    for case in world.rows(store.cases)[len(moments["development"].cases) :]
                )
            ),
            "one finished case and two that wait",
        )
        killed.kill()
        keep("killed", None, "test")

        failing = world.start(*ON_TEST, trouble={"flaky/system2": "400"})
        keep("failed once", failing.done(), "test")
        keep("complete", world.start(*ON_TEST).done(), "test")
        # With nothing to ask, no room for calls is needed either.
        keep("nothing left", world.start(*ON_TEST[:-1], "0.000001").done(), "test")

        keep_scores = open_store(world.var / "evaluation" / "telemetry.sqlite")
        with store.read_session(keep_scores) as session:
            rows = session.execute(score_table.select()).mappings()
            moments["scores"] = Moment(None, [dict(row) for row in rows], [], {}, [])
        keep_scores.dispose()
        moments["ledger"] = Moment(None, world.rows(store.ledger), [], {}, [])
        moments["audit"] = Moment(None, world.rows(store.audit), [], {}, [])
        yield moments
    finally:
        world.close()


def labels(
    correct: int = 0, wrong: int = 0, abstained: int = 0, invalid: int = 0
) -> dict[str, int]:
    """Counts of the four labels."""
    return {"correct": correct, "wrong": wrong, "abstained": abstained, "invalid": invalid}


# Development


def test_each_arm_and_repeat_is_a_run_in_a_book_of_its_own(story: dict[str, Moment]) -> None:
    runs = story["development"].runs

    assert sorted(run["arm"] for run in runs) == ["both", "system1", "system2"]
    assert len({run["book_id"] for run in runs}) == 3
    for run in runs:
        assert (run["kind"], run["split"], run["repeat"]) == ("evaluation", "development", 0)
        assert run["snapshot"]["mode"] == "live"
        assert run["manifest_hash"]


def test_what_each_arm_was_asked(story: dict[str, Moment]) -> None:
    """The arm of System 2 has nothing from Jev, not even its check."""
    moment = story["development"]
    everyone = {item.name for item in DEVELOPMENT}

    assert moment.requests("system1") == dict.fromkeys(everyone, 2)
    # Alone: every case once. In the full flow: `fix` once, and `retreat` twice.
    assert moment.requests("system2") == {"sure": 1, "wait": 1, "fix": 2, "retreat": 3}
    assert moment.requests("check") == {"fix": 1, "retreat": 2}
    assert moment.requests("baseline") == dict.fromkeys(everyone, 1)


def test_the_third_baseline_sees_the_notes_and_all_type_names_only(
    story: dict[str, Moment],
) -> None:
    bodies = [row["body"] for row in story["development"].log if row.get("purpose") == "baseline"]

    assert len(bodies) == 4
    for body in bodies:
        assert set(body["questions"]) == {"type"}
        assert set(body["questions"]["type"]["criteria"]) == {
            "settlement_pending",
            "fee_retained_correctly",
            "duplicate_refund",
            "refund_too_low",
            "refund_too_high",
            "airline_short_settlement",
            "posted_to_wrong_booking",
            "chargeback_and_refund",
            "insufficient_evidence",
        }
        text = json.dumps(body, ensure_ascii=False)
        assert "NOTE-MARKER" in text
        for hidden in (
            "case-",
            "booking-",
            "payment-",
            "refund-7",
            "REFERENCE-MARKER",
            "€",
            "2026-",
            "16000",
            "day_counts",
        ):
            assert hidden not in text, hidden


def test_the_report_of_development(story: dict[str, Moment]) -> None:
    report = story["development"].report
    arms = report["arms"]

    assert arms["system1"]["labels"] == labels(3, 1)  # `fix` is wrong
    assert arms["system2"]["labels"] == labels(4)
    assert arms["both"]["labels"] == labels(3, 1)  # `retreat` is wrong after its check
    assert arms["both"]["closed_without_person"] == 1  # `wait`
    assert arms["both"]["routing"]["escalated"] == 2
    assert arms["both"]["routing"]["corrected"] == 1
    assert arms["both"]["routing"]["spoiled"] == 1
    assert arms["system1"]["cost_nusd"] == 4 * JEV_COST
    assert arms["system2"]["cost_nusd"] == 4 * ASK_COST
    assert arms["both"]["cost_nusd"] == 4 * JEV_COST + 3 * (ASK_COST + JEV_COST)
    assert report["baselines"]["jev_notes_only"] == 1, BASELINE_RIGHT
    assert report["verdict"] is None  # one run a case
    assert report["verdict_by_repeat"][0]["worth_it"] is False
    assert report["test_log"] == {"starts": 0, "manifests": 0}


# The test split


def test_a_kill_loses_no_finished_case_run_and_pays_for_none_twice(
    story: dict[str, Moment],
) -> None:
    before, after = story["killed"], story["nothing left"]
    states = {(case["run_id"], case["case_id"]): case for case in after.cases}
    finished = [case for case in before.cases if case["state"] in FINISHED]

    assert len(finished) > len(DEVELOPMENT) * 3
    for case in finished:
        assert states[case["run_id"], case["case_id"]] == case

    done = {i: row for i, row in before.attempts.items() if row["status"] == "completed"}
    assert {i: after.attempts[i] for i in done} == done
    same_call = ("workflow_id", "purpose", "turn", "revision", "output_try", "request_hash")
    paid = Counter(
        tuple(row[name] for name in same_call)
        for row in after.attempts.values()
        if row["status"] == "completed"
    )
    assert set(paid.values()) == {1}


def test_the_case_that_was_waiting_goes_on_in_its_own_run(story: dict[str, Moment]) -> None:
    lost = [row for row in story["killed"].attempts.values() if row["status"] == "started"]
    after = story["failed once"]
    waiting = next(row for row in lost if row["purpose"] == "check")

    case = next(
        case
        for case in after.cases
        if (case["run_id"], case["case_id"]) == (waiting["run_id"], waiting["case_id"])
    )
    assert case["state"] in FINISHED
    assert after.attempts[waiting["id"]]["cost_nusd"] is None  # still unknown, and not zero


def test_a_failed_case_run_is_said_and_leaves_no_verdict(story: dict[str, Moment]) -> None:
    moment = story["failed once"]

    assert moment.done is not None and moment.done.code == 1
    assert "1 invalid" in moment.done.err
    assert moment.report["left"] == {"invalid": 1, "unfinished": 0}
    assert moment.report["verdict"] is None
    assert moment.report["verdict_by_repeat"] == [None, None, None]


def test_only_the_failed_case_run_is_run_again(story: dict[str, Moment]) -> None:
    before, moment = story["failed once"], story["complete"]
    new = moment.runs[len(before.runs) :]

    assert moment.done is not None and moment.done.code == 0, moment.done
    assert len(new) == 1
    (case,) = [case for case in moment.cases if case["run_id"] == new[0]["id"]]
    assert case["case_id"] == "case-flaky"
    failed = [row for row in before.attempts.values() if row["status"] == "failed"]
    (old,) = [run for run in before.runs if run["id"] == failed[0]["run_id"]]
    assert {k: new[0][k] for k in ("arm", "repeat", "split", "manifest_hash", "snapshot")} == {
        k: old[k] for k in ("arm", "repeat", "split", "manifest_hash", "snapshot")
    }
    assert {row["case"] for row in moment.log if row["what"] == "request"} == {"flaky"}


def test_when_nothing_is_left_nothing_is_asked(story: dict[str, Moment]) -> None:
    before, moment = story["complete"], story["nothing left"]

    assert moment.done is not None and moment.done.code == 0, moment.done
    assert not [row for row in moment.log if row["what"] == "request"]
    assert (moment.runs, moment.attempts) == (before.runs, before.attempts)


def test_the_report_of_the_test_split(story: dict[str, Moment]) -> None:
    """System 1 is right about `easy` only, and System 2 about all four.

    The kill cuts off calls whose cost stays unknown, and how many depends on the moment. What is
    known is too much for the full flow: 119,325 of 61,100. So it is not cheap, or nobody knows.
    """
    report = story["complete"].report
    arms = report["arms"]

    assert report["left"] == {"invalid": 0, "unfinished": 0}
    assert (report["cases"], report["repeats"]) == (4, 3)
    assert arms["system1"]["labels"] == labels(1, 3)
    assert arms["system2"]["labels"] == labels(4)
    assert arms["both"]["labels"] == labels(4)
    assert [arms[arm]["case_runs"] for arm in arms] == [12, 12, 12]
    names = ("near_system2", "ahead_of_system1", "no_more_wrong")
    assert {name: report["verdict"][name] for name in names} == dict.fromkeys(names, True)
    assert report["verdict"]["worth_it"] is report["verdict"]["cheap_enough"]
    assert report["verdict"]["cheap_enough"] in (None, False)
    assert {arm: arms[arm]["known_cost_nusd"] for arm in arms} == {
        "system1": 12 * JEV_COST,
        "system2": 12 * ASK_COST,
        "both": 12 * JEV_COST + 9 * (ASK_COST + JEV_COST),
    }
    assert len(report["verdict_by_repeat"]) == 3


def test_every_start_on_the_test_split_is_counted(story: dict[str, Moment]) -> None:
    """The one that was killed too."""
    assert story["complete"].report["test_log"] == {"starts": 3, "manifests": 1}
    starts = [row for row in story["audit"].runs if row["action"] == "evaluation.start"]
    assert [row["detail"]["split"] for row in starts] == ["development", *["test"] * 4]
    assert {row["actor"] for row in starts} == {"cli:local"}


def test_an_outcome_score_for_every_case_run(story: dict[str, Moment]) -> None:
    scores = [row for row in story["scores"].runs if row["name"] == "outcome"]
    last = story["nothing left"]
    traces = {case["traceparent"].split("-")[1] for case in last.cases}

    assert {row["trace_id"] for row in scores} == traces
    assert len(scores) == len(last.cases) == 4 * 3 + 4 * 9 + 1
    values = Counter(json.loads(row["value"]) for row in scores)
    # Wrong: one and one in development; three cases three times for System 1 in the test split.
    assert values == {"correct": 12 - 2 + 36 - 9, "wrong": 2 + 9, "invalid": 1}
    repeats = Counter(row["id"].rsplit("-", 1)[1] for row in scores)
    assert repeats["1"] in (12, 13)


def test_nobody_decides_and_nothing_is_posted(story: dict[str, Moment]) -> None:
    assert story["ledger"].runs == []
    assert {case["state"] for case in story["nothing left"].cases} == set(FINISHED)


def test_the_truth_is_never_opened_while_models_are_asked(story: dict[str, Moment]) -> None:
    for name in ("development", "failed once", "complete"):
        what = [row["what"] for row in story[name].log]
        first = what.index("request")
        last = len(what) - what[::-1].index("request")
        assert "truth" not in what[first:last], name
        assert "truth" in what[last:], name


def test_nothing_that_a_command_prints_is_about_a_single_case(story: dict[str, Moment]) -> None:
    for name in ("development", "failed once", "complete", "nothing left"):
        done = story[name].done
        assert done is not None
        assert_private(done.out + done.err)
