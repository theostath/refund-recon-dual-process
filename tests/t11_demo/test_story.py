"""The plain `recon demo`: what one screen says, against what the databases hold."""

import re
from collections.abc import Callable

import pytest
from t11_fake import JEV_COST, STORY, SYSTEM2_COST
from t11_runs import PERSONS_OWN, SECRETS
from t11_support import WIDTH, Finished, Told, euros, one_line

from recon import store
from recon.config import Thresholds
from recon.domain import case_workflow_id, decision_workflow_id
from recon.facts import RefundCase, compute_facts
from recon.generate import load_served

pytestmark = pytest.mark.integration

ABSOLUTE = re.compile(r"\b[A-Za-z]:[\\/]|(?<![\w.])/(home|Users|root|tmp|private|var)/")


@pytest.fixture
def run(finished: Callable[[str], Finished]) -> Finished:
    """`recon demo` without options, in a folder whose `.env` would lead it astray."""
    return finished("persons")


@pytest.fixture
def told(run: Finished) -> Told:
    """What it says about its only case."""
    assert run.code == 0, run.shown()
    (only,) = run.cases()
    return only


def the_case() -> RefundCase:
    return next(case for case in load_served() if case.id == STORY)


def test_it_replays_the_default_model_whatever_the_settings_say(run: Finished) -> None:
    assert run.code == 0, run.shown()
    assert "replay" in run.head()["Mode"]
    assert run.head()["System 2"].startswith("anthropic/claude-haiku-5.5")
    assert "effort low" in run.head()["System 2"]
    (row,) = run.rows(store.runs)
    assert row["snapshot"]["mode"] == "replay"
    assert row["snapshot"]["system2"]["model"] == "anthropic/claude-haiku-5.5"
    assert row["snapshot"]["thresholds"]["confidence"] == Thresholds().confidence
    assert {one["mode"] for one in run.rows(store.attempts)} == {"replay"}
    assert run.network == []


def test_the_story_is_told_in_the_order_it_happened(told: Told) -> None:
    assert told.labels == [
        "Case",
        "Jev",
        "Went further",
        "Worker started",
        "Worker killed",
        "Worker restarted",
        "Reused",
        "Lost",
        "Proposal",
        "Explanation",
        "Approved by",
        "Ledger",
        "Trace",
        "Cost",
        "Ended",
    ]


def test_what_the_case_is(told: Told) -> None:
    case = the_case()
    assert STORY in told["Case"]
    assert euros(case.payment.amount_cents) in told["Case"]
    notes = [text for label, text in told.lines if label == "Note"]
    assert len(notes) == len(case.notes)
    for shown, note in zip(notes, case.notes, strict=True):
        assert one_line(note.text) in shown


def test_what_jev_thought_and_why_it_went_further(run: Finished, told: Told) -> None:
    (row,) = run.rows(store.cases)
    assert "(duplicate_refund)" in told["Jev"]
    assert row["reasons"] == ["low_confidence", "high_value"]
    assert re.findall(r"\((\w+)\)", told["Went further"]) == row["reasons"]
    # The codes alone would say nothing to somebody who has not read the code.
    assert len(re.sub(r"\(\w+\)", "", told["Went further"]).split()) >= 4


def test_the_kill_is_real(run: Finished, told: Told) -> None:
    first, second = run.workers
    assert first != second
    assert told.number("Worker started", "process") == first
    assert told.number("Worker killed", "process") == first
    assert told.number("Worker restarted", "process") == second
    assert told.number("Worker killed", "exit code") != 0
    assert "mid_model_call" in told["Worker killed"]
    assert "PENDING" in told["Worker killed"]
    (point,) = run.rows(store.crash_points)
    assert (point["name"], point["case_id"], point["system"]) == (
        "mid_model_call",
        STORY,
        "system2",
    )
    assert point["cleared_at"] is not None
    # DBOS itself says that the case's workflow was taken up a second time.
    (case,) = run.rows(store.cases)
    workflow = run.workflows()[case_workflow_id(case["run_id"], STORY)]
    assert workflow.status == "SUCCESS"
    assert (workflow.recovery_attempts or 0) >= 2


def test_the_calls_reused_and_lost(run: Finished, told: Told) -> None:
    attempts = run.rows(store.attempts)
    assert [(a["purpose"], a["turn"], a["status"]) for a in attempts] == [
        ("system1", 0, "completed"),
        ("system2", 0, "started"),
        ("system2", 0, "completed"),
        ("system2", 1, "completed"),
        ("check", 1, "completed"),
    ]
    first, second = run.workers
    assert [a["process_id"] for a in attempts] == [first, first, second, second, second]
    assert told.number("Reused") == 1
    assert "Jev" in told["Reused"]
    assert told.number("Lost") == 1
    assert "System 2" in told["Lost"]
    assert "cost unknown" in told["Lost"]
    known = 2 * JEV_COST + 2 * SYSTEM2_COST
    assert sum(a["cost_nusd"] or 0 for a in attempts) == known
    assert f"${known / 1e9:.6f}" in told["Cost"]
    assert "replayed, not spent" in told["Cost"]
    assert "unknown" in told["Cost"]


def test_the_proposal_the_approval_and_the_only_entry(run: Finished, told: Told) -> None:
    (entry,) = run.rows(store.ledger)
    proposed = next(
        c for c in compute_facts(the_case()).candidates if c.type == "posted_to_wrong_booking"
    )
    assert (entry["case_id"], entry["candidate_id"]) == (STORY, proposed.id)
    assert "(posted_to_wrong_booking)" in told["Proposal"]
    assert euros(proposed.amount_cents) in told["Proposal"]
    assert "FIRST-WORDS" in told["Explanation"]
    assert told.number("Ledger") == 1
    assert euros(entry["amount_cents"]) in told["Ledger"]
    assert "the script" in told["Approved by"]
    assert run.role_of(entry["decided_by"]) == "senior_approver"  # over €500
    (started,) = run.rows(store.runs)
    assert run.role_of(started["started_by"]) == "operator"
    (decision,) = run.rows(store.decisions)
    assert (decision["kind"], decision["status"]) == ("approve", "done")
    assert run.workflows()[decision_workflow_id(entry["review_item_id"])].status == "SUCCESS"
    assert "(posted)" in told["Ended"]


def test_one_trace(run: Finished, told: Told) -> None:
    (case,) = run.rows(store.cases)
    spans = run.spans(case["run_id"], STORY)
    assert "case.post" in {span.name for span in spans}
    # The calls of both workers are in it, the lost one too.
    calls = {span.attributes.get("attempt_id") for span in spans}
    assert {row["id"] for row in run.rows(store.attempts)} <= calls
    assert {span.trace_id for span in spans} == {case["traceparent"].split("-")[1]}
    assert case["traceparent"].split("-")[1] in told["Trace"]


def test_a_second_time_is_like_the_first(finished: Callable[[str], Finished]) -> None:
    first, second = finished("persons"), finished("again")
    assert second.code == 0, second.shown()
    assert second.demo != first.demo
    assert second.cases()[0].labels == first.cases()[0].labels
    assert second.cases()[0].number("Ledger") == 1
    assert len(second.rows(store.ledger)) == 1


def test_the_persons_files_are_left_alone(finished: Callable[[str], Finished]) -> None:
    for name in ("persons", "again"):
        run = finished(name)
        assert run.demo is not None, run.shown()
        assert f"Saved in: demo/{run.demo.name}\n" in run.out
        assert (run.data / "application.sqlite").read_text(encoding="utf-8") == PERSONS_OWN
        new = f"demo/{run.demo.name}/"
        others = {path: one for path, one in run.files_after.items() if not path.startswith(new)}
        assert others == run.files_before
        assert len(run.files_after) > len(others)


@pytest.mark.parametrize(
    "name",
    [
        "persons",
        "every",
        "check",
        "faults",
        "one-missing",
        "disarmed",
        "person",
        "end-of-input",
        "ctrl-c-at-prompt",
        "ctrl-c-in-call",
        "recorded",
        "no-budget",
        "other-model",
        "broken-worker",
        "dying-worker",
        "dying-later",
        "no-keys",
        "bad-model",
        "record-in-replay",
    ],
)
def test_every_output_is_safe_and_readable(finished: Callable[[str], Finished], name: str) -> None:
    run = finished(name)
    printed = run.out + run.err
    assert "invalid choice: 'demo'" not in printed, "there is no such command"
    assert len(printed) > 40
    assert "\\x" not in printed  # what `backslashreplace` makes of a byte that is not ASCII
    assert all(" " <= character <= "~" or character == "\n" for character in printed)
    assert "Traceback" not in printed
    for secret in (*SECRETS, "only-for-t11"):
        assert secret not in printed + run.command_lines
    assert ABSOLUTE.search(printed) is None, printed
    assert max(len(line) for line in run.out.splitlines() or [""]) <= WIDTH
    assert run.worker_left is None
    assert run.network == []


@pytest.mark.parametrize("name", ["persons", "every", "person"])
def test_a_case_fits_a_screen(finished: Callable[[str], Finished], name: str) -> None:
    run = finished(name)
    before = len(run.out.split("Case: ", 1)[0].splitlines())
    heights = [told.height for told in run.cases()]
    assert heights
    assert max(heights) + before <= 40
