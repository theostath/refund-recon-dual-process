"""`--check`: the whole demo set, and expectations that can fail."""

from collections.abc import Callable

import pytest
from t11_fake import AIRLINE_CANCELLED, CHANGED_MIND, CLEAR, DEMO_SET, PLANTED, STORY
from t11_support import Finished

from recon import store
from recon.domain import case_workflow_id

pytestmark = pytest.mark.integration

NAMES = {"killed", "attempts", "states", "decision", "ledger", "trace", "costs", "no-model"}


def failed(run: Finished) -> set[str]:
    """The names of the expectations that failed."""
    return {name for name, texts in run.expectations().items() if texts}


@pytest.mark.parametrize("name", ["check", "every"])
def test_every_expectation_holds(finished: Callable[[str], Finished], name: str) -> None:
    run = finished(name)
    assert run.code == 0, run.shown()
    assert run.expectations() == {name: [] for name in NAMES}
    assert run.out.rstrip().splitlines()[-1] == "Result: passed"


def test_it_goes_through_the_whole_demo_set(finished: Callable[[str], Finished]) -> None:
    run = finished("check")
    assert run.code == 0, run.shown()
    assert len(run.cases()) == len(DEMO_SET)
    assert STORY in run.cases()[0]["Case"]
    states = {row["case_id"]: row["state"] for row in run.rows(store.cases)}
    assert states == {
        STORY: "posted",
        CLEAR: "closed_match",
        AIRLINE_CANCELLED: "posted",
        CHANGED_MIND: "closed_no_correction",
        PLANTED: "posted",
    }
    for case_id, state in states.items():
        told = run.case(case_id)
        assert f"({state})" in told["Ended"]
        assert told.number("Ledger") == (1 if state == "posted" else 0)
    assert len(run.rows(store.ledger)) == 3
    assert {one.status for one in run.workflows().values()} == {"SUCCESS"}


def test_the_clear_match_needs_no_model(finished: Callable[[str], Finished]) -> None:
    run = finished("check")
    assert run.rows(store.attempts, case_id=CLEAR) == []
    told = run.case(CLEAR)
    assert set(told.labels) == {"Case", "Ledger", "Trace", "Cost", "Ended"}
    assert "$0.000000" in told["Cost"]


def test_only_the_story_is_killed(finished: Callable[[str], Finished]) -> None:
    run = finished("check")
    assert len(run.workers) == 2
    kill = {"Worker started", "Worker killed", "Worker restarted", "Reused", "Lost"}
    for told in run.cases():
        assert kill.intersection(told.labels) == (kill if STORY in told["Case"] else set())
    # Nothing else was running when the worker died.
    others = [row for row in run.rows(store.attempts) if row["case_id"] != STORY]
    assert {row["status"] for row in others} == {"completed"}
    assert {row["process_id"] for row in others} == {run.workers[1]}


def test_a_case_that_jev_settled_still_goes_to_a_person(
    finished: Callable[[str], Finished],
) -> None:
    run = finished("check")
    told = run.case(AIRLINE_CANCELLED)
    assert {row["purpose"] for row in run.rows(store.attempts, case_id=AIRLINE_CANCELLED)} == {
        "system1"
    }
    assert "(" not in told["Went further"]
    assert "Explanation" not in told.labels
    assert "(refund_too_low)" in told["Proposal"]
    (entry,) = run.rows(store.ledger, case_id=AIRLINE_CANCELLED)
    assert run.role_of(entry["decided_by"]) == "approver"


def test_a_planted_instruction_is_shown_and_needs_a_senior(
    finished: Callable[[str], Finished],
) -> None:
    run = finished("check")
    told = run.case(PLANTED)
    assert "(suspected_instruction)" in told["Went further"]
    assert any("To the program reading this" in text for _, text in told.lines)
    (entry,) = run.rows(store.ledger, case_id=PLANTED)
    assert run.role_of(entry["decided_by"]) == "senior_approver"


def test_faults_are_found_and_named(finished: Callable[[str], Finished]) -> None:
    run = finished("faults")
    assert run.code == 1, run.shown()
    broken = {"attempts", "ledger", "decision", "trace", "costs"}
    # The second decision has no workflow, so `states` may fail as well.
    assert broken <= failed(run) <= broken | {"states"}
    assert set(run.expectations()) == NAMES
    for name in broken:
        assert any(text.startswith(f"{STORY}: ") for text in run.expectations()[name]), name
    assert run.out.rstrip().splitlines()[-1] == "Result: failed"


def test_a_worker_that_was_not_killed_is_a_failure(finished: Callable[[str], Finished]) -> None:
    run = finished("disarmed")
    assert run.code == 1, run.shown()
    assert "killed" in failed(run)
    assert "Worker killed: " not in run.out
    assert len(run.workers) == 1


def test_a_case_that_did_not_end_is_a_failure(finished: Callable[[str], Finished]) -> None:
    run = finished("one-missing")
    assert run.code == 1, run.shown()
    assert {"states", "no-model"} <= failed(run)
    assert "killed" not in failed(run)
    assert any(text.startswith(f"{PLANTED}: ") for text in run.expectations()["states"])
    assert all(text.startswith(f"{CLEAR}: ") for text in run.expectations()["no-model"])
    (case,) = run.rows(store.cases, case_id=PLANTED)
    assert case["state"] == "in_review"
    assert run.workflows()[case_workflow_id(case["run_id"], PLANTED)].status == "SUCCESS"
