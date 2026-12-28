"""Whoever sits at a terminal decides. Ctrl+C ends everything."""

import re
from collections.abc import Callable

import pytest
from t11_fake import AIRLINE_CANCELLED, DEMO_SET, PLANTED, STORY
from t11_support import Finished

from recon import store

pytestmark = pytest.mark.integration


def test_yes_approves(finished: Callable[[str], Finished]) -> None:
    run = finished("person")
    assert run.code == 0, run.shown()
    told = run.case(STORY)
    assert re.search(r"\byou\b", told["Approved by"])
    assert "the script" not in run.out
    assert told.number("Ledger") == 1
    # The empty line and "maybe" were no answers: the next question took the "YES".
    (entry,) = run.rows(store.ledger, case_id=STORY)
    (decision,) = run.rows(store.decisions, review_item_id=entry["review_item_id"])
    assert decision["kind"] == "approve"


def test_the_proposal_is_shown_before_the_question(finished: Callable[[str], Finished]) -> None:
    run = finished("person")
    assert (
        0 < run.out.find("\nProposal: ") < run.out.find("\nExplanation: ") < run.out.find("maybe")
    )


def test_no_rejects_and_posts_nothing(finished: Callable[[str], Finished]) -> None:
    run = finished("person")
    assert run.code == 0, run.shown()
    told = run.case(AIRLINE_CANCELLED)
    assert re.search(r"\byou\b", told["Rejected by"])
    assert "Approved by" not in told.labels
    assert told.number("Ledger") == 0
    assert "(closed_rejected)" in told["Ended"]
    assert run.rows(store.ledger, case_id=AIRLINE_CANCELLED) == []
    (item,) = run.rows(store.review_items, case_id=AIRLINE_CANCELLED)
    (decision,) = run.rows(store.decisions, review_item_id=item["id"])
    assert (decision["kind"], decision["status"]) == ("reject", "done")


def test_all_cases_asks_about_each_and_judges_nothing(
    finished: Callable[[str], Finished],
) -> None:
    run = finished("person")
    assert run.code == 0, run.shown()
    assert len(run.cases()) == len(DEMO_SET)
    assert len(run.rows(store.decisions)) == len(DEMO_SET) - 1  # all but the clear match
    assert {row["case_id"] for row in run.rows(store.ledger)} == {STORY, PLANTED}
    assert run.expectations() == {}
    assert "Result:" not in run.out


def test_the_end_of_input_decides_nothing(finished: Callable[[str], Finished]) -> None:
    run = finished("end-of-input")
    assert run.code == 1, run.shown()
    assert len(run.err.splitlines()) == 1
    assert run.rows(store.decisions) == []
    assert [row["state"] for row in run.rows(store.cases)] == ["in_review"]
    assert run.worker_left is None


def test_ctrl_c_at_the_question(finished: Callable[[str], Finished]) -> None:
    run = finished("ctrl-c-at-prompt")
    assert run.code == 130, run.shown()
    assert len(run.workers) == 2
    assert run.worker_left is None
    assert run.rows(store.decisions) == []


def test_ctrl_c_while_a_model_does_not_answer(finished: Callable[[str], Finished]) -> None:
    run = finished("ctrl-c-in-call")
    assert run.code == 130, run.shown()
    # The second worker was waiting for System 2 when it had to go.
    assert [one["pid"] for one in run.requests if one["system"] == "system2"] == [run.workers[1]]
    assert run.worker_left is None
    assert run.rows(store.review_items, case_id=STORY) == []
