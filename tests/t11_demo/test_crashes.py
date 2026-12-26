"""`--crash all`: each crash point gives what the table in section 4 says."""

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass

import pytest
from t11_fake import JEV_COST, STORY, SYSTEM2_COST
from t11_support import Finished, Told, in_order

from recon import store
from recon.domain import case_workflow_id, decision_workflow_id

pytestmark = pytest.mark.integration

LEDGER = "after_ledger_commit_before_checkpoint"


@dataclass(frozen=True)
class Expected:
    """One row of the table, for a case with four calls."""

    point: str
    attempts: tuple[str, ...]  # statuses of the attempts for the call at the crash point
    reused: int
    lost: int


# System 2's first call is the second of four. For the ledger's point, no call is made again.
TABLE = [
    Expected("mid_model_call", ("started", "completed"), 1, 1),
    Expected("after_response_before_save", ("started", "completed"), 1, 1),
    Expected("after_save_before_checkpoint", ("completed",), 2, 0),
    Expected(LEDGER, ("completed",), 4, 0),
]


@pytest.fixture
def run(finished: Callable[[str], Finished]) -> Finished:
    """The story once for each crash point, then the rest of the demo set."""
    return finished("every")


@pytest.fixture(params=range(len(TABLE)), ids=[one.point for one in TABLE])
def place(request: pytest.FixtureRequest) -> int:
    """Which of the four stories."""
    return int(request.param)


@pytest.fixture
def told(run: Finished, place: int) -> Told:
    """What the output says about that story."""
    assert run.code == 0, run.shown()
    stories = [one for one in run.cases() if STORY in one["Case"]]
    assert len(stories) == len(TABLE)
    return stories[place]


def run_id(run: Finished, place: int) -> str:
    return str(run.rows(store.cases, case_id=STORY)[place]["run_id"])


def test_attempts_are_those_of_the_table(run: Finished, told: Told, place: int) -> None:
    expected = TABLE[place]
    attempts = run.rows(store.attempts, run_id=run_id(run, place))
    crashed = [a["status"] for a in attempts if (a["purpose"], a["turn"]) == ("system2", 0)]
    assert crashed == list(expected.attempts)
    others = Counter((a["purpose"], a["turn"]) for a in attempts)
    del others["system2", 0]
    assert others == {("system1", 0): 1, ("system2", 1): 1, ("check", 1): 1}
    killed = told.number("Worker killed", "process")
    before = [a for a in attempts if a["process_id"] == killed]
    assert sum(a["status"] == "completed" for a in before) == expected.reused
    assert sum(a["status"] == "started" for a in before) == expected.lost


def test_the_output_says_what_was_reused_and_lost(told: Told, place: int) -> None:
    expected = TABLE[place]
    assert told.number("Reused") == expected.reused
    assert told.number("Lost") == expected.lost
    assert ("cost unknown" in told["Lost"]) == bool(expected.lost)
    assert ("unknown" in told["Cost"]) == bool(expected.lost)
    assert f"${(2 * JEV_COST + 2 * SYSTEM2_COST) / 1e9:.6f}" in told["Cost"]


def test_each_kill_is_real(run: Finished, told: Told, place: int) -> None:
    killed = told.number("Worker killed", "process")
    restarted = told.number("Worker restarted", "process")
    assert killed != restarted
    assert {killed, restarted} <= set(run.workers)
    assert TABLE[place].point in told["Worker killed"]
    assert told.number("Worker killed", "exit code") != 0
    assert "PENDING" in told["Worker killed"]
    point = run.rows(store.crash_points)[place]
    assert (point["name"], point["cleared_at"] is not None) == (TABLE[place].point, True)
    workflow_id = case_workflow_id(run_id(run, place), STORY)
    if TABLE[place].point == LEDGER:
        (item,) = run.rows(store.review_items, run_id=run_id(run, place))
        workflow_id = decision_workflow_id(item["id"])
    assert (run.workflows()[workflow_id].recovery_attempts or 0) >= 2


def test_each_story_has_one_decision_and_one_entry(run: Finished, told: Told, place: int) -> None:
    where = {"run_id": run_id(run, place)}
    (item,) = run.rows(store.review_items, **where)
    (decision,) = run.rows(store.decisions, review_item_id=item["id"])
    assert decision["status"] == "done"
    assert len(run.rows(store.ledger, **where)) == 1
    assert told.number("Ledger") == 1
    assert "(posted)" in told["Ended"]


def test_the_ledgers_crash_comes_after_the_approval(told: Told, place: int) -> None:
    kill = ("Worker killed", "Worker restarted")
    if TABLE[place].point == LEDGER:
        assert in_order(told.labels, "Proposal", "Approved by", *kill, "Ledger")
    else:
        assert in_order(told.labels, *kill, "Proposal", "Approved by", "Ledger")


def test_every_repetition_has_its_own_book(run: Finished) -> None:
    assert run.code == 0, run.shown()
    books = [row["book_id"] for row in run.rows(store.ledger, case_id=STORY)]
    assert len(set(books)) == len(TABLE)
    # The same worker is never killed twice, and no worker is left over.
    killed = [one.number("Worker killed", "process") for one in run.cases()[: len(TABLE)]]
    assert len(set(killed)) == len(TABLE)
