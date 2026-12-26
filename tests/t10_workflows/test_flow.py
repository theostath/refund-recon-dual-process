"""Cases of every kind through one worker that stays up, with Langfuse not configured."""

import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pytest
from t10_cases import (
    EXPLANATION,
    HOSTILE,
    NOTE_MARKER,
    TEXT_MARKER,
    candidate_id,
    candidate_ids,
)
from t10_fake import JEV_COST, SYSTEM2_COST
from t10_support import REJECT, World, case_target, replace_with, wait_until

from recon import store
from recon.domain import Decision, decision_workflow_id
from recon.permissions import PermissionDenied
from recon.telemetry import open_store, read_status

pytestmark = pytest.mark.integration

CASES = (
    "clear",
    "sure-pending",
    "sure-short",
    "pending",
    "pending-check-down",
    "pending-check-fails",
    "pending-s1-down",
    "pending-hostile-tool",
    "high",
    "s2-down",
    "s2-refuses",
    "recovers",
    "too-many-notes",
    "violations",
    "unknown-to-worker",
    "cancelled",
    "cancelled-retry",
)
LATER = ("outside", "arm-1", "arm-2", "arm-both", "no-recording")


@dataclass(frozen=True)
class Flow:
    """The world and its first run."""

    world: World
    run_id: str


@pytest.fixture(scope="module")
def flow(worlds: Callable[..., World]) -> Flow:
    """A worker that looks for forgotten work once an hour: all it does, the service queued."""
    world = worlds(*CASES, *LATER)
    known = tuple(name for name in world.names if name != "unknown-to-worker")
    world.start_worker(cases=known)
    # Until DBOS has made its tables nobody can queue; the first look at start covers that.
    return Flow(world, world.start(*CASES))


# How cases end. (state, cause, reasons)

ENDINGS = {
    "clear": ("closed_match", None, ()),
    "sure-pending": ("closed_no_correction", None, ()),
    "sure-short": ("in_review", "approval", ()),
    "pending": ("closed_no_correction", None, ("low_confidence",)),
    "pending-check-down": ("in_review", "check_unavailable", ("low_confidence",)),
    "pending-check-fails": ("in_review", "check_failed", ("low_confidence",)),
    "pending-s1-down": ("in_review", "approval", ("s1_unavailable",)),
    "pending-hostile-tool": (
        "in_review",
        "approval",
        ("low_confidence", "suspected_instruction"),
    ),
    "high": ("in_review", "approval", ("high_value",)),
    "s2-down": ("in_review", "system2_unavailable", ("low_confidence",)),
    "s2-refuses": ("in_review", "system2_unavailable", ("low_confidence",)),
    "recovers": ("in_review", "approval", ("low_confidence",)),
    "too-many-notes": ("in_review", "input_limit", ()),
    "violations": ("in_review", "tool_violations", ("low_confidence",)),
}
CALLS = {
    "clear": [],
    "sure-pending": ["system1"],
    "sure-short": ["system1"],
    "pending": ["system1", "system2", "check"],
    "pending-check-down": ["system1", "system2", *["check"] * 4],
    "pending-check-fails": ["system1", "system2", "check", "system2", "check"],
    "pending-s1-down": [*["system1"] * 4, "system2", "check"],
    "pending-hostile-tool": ["system1", "system2", "screen", "system2", "check"],
    "high": ["system1", "system2", "check"],
    "s2-down": ["system1", *["system2"] * 4],
    "s2-refuses": ["system1", "system2"],
    "recovers": [*["system1"] * 3, *["system2"] * 4, "check"],
    "too-many-notes": [],
    "violations": ["system1", "system2"],
}
PROPOSED = {
    "sure-short": "refund_too_low",
    "pending-check-down": "settlement_pending",
    "pending-check-fails": "settlement_pending",
    "pending-s1-down": "settlement_pending",
    "pending-hostile-tool": "settlement_pending",
    "high": "refund_too_low",
    "recovers": "refund_too_low",
}


@pytest.mark.parametrize("name", ENDINGS)
def test_how_a_case_ends(flow: Flow, name: str) -> None:
    """Section 3 and its table of failures; AC-2 for the clear case."""
    world, (state, cause, reasons) = flow.world, ENDINGS[name]
    view = world.wait(flow.run_id, name)
    assert (view.state, view.cause, view.reasons) == (state, cause, reasons)
    # One attempt for each request: at most four for a call that can be tried again.
    assert [a.purpose for a in view.attempts] == CALLS[name]
    assert world.requests(name) == CALLS[name]
    proposed = PROPOSED.get(name)
    assert view.proposed_candidate_id == (proposed and candidate_id(name, proposed))
    case = world.row(store.cases, run_id=flow.run_id, case_id=f"case-{name}")
    assert case["closed_without_person"] == (state != "in_review")
    if state == "closed_no_correction":
        assert case["final_candidate_id"] == candidate_id(name, "settlement_pending")
    world.wait_success(case_target(flow.run_id, name))


def test_what_is_saved_with_a_case(flow: Flow) -> None:
    world = flow.world
    view = world.wait(flow.run_id, "high")
    assert (view.run_id, view.case_id) == (flow.run_id, "case-high")
    assert (view.model, view.effort) == ("anthropic/claude-haiku-5.5", "low")
    case = world.row(store.cases, run_id=flow.run_id, case_id="case-high")
    item = world.row(store.review_items, case_id="case-high")
    assert item["id"] == view.review_item_id
    assert case["facts"]["amount_at_stake_cents"] == 70_000
    assert case["s1_result"]["confidence_a"] == 0.95
    assert case["proposal"]["explanation"] == item["proposal"]["explanation"] == EXPLANATION
    assert case["check_result"]["status"] == item["check_result"]["status"] == "passed"
    assert view.cost_nusd == 2 * JEV_COST + SYSTEM2_COST
    assert view.unknown_costs == 0
    failed = world.wait(flow.run_id, "s2-down")
    assert failed.unknown_costs == 4
    assert failed.error is not None
    down = world.wait(flow.run_id, "pending-check-down")
    assert down.state == "in_review"
    row = world.row(store.cases, run_id=flow.run_id, case_id="case-pending-check-down")
    assert row["check_result"]["status"] == "unavailable"


def test_guardrails_leave_rows_and_spans(flow: Flow) -> None:
    world = flow.world
    expected = {
        "too-many-notes": ["input/max_notes/stopped"],
        "pending-hostile-tool": ["tools/suspected_instruction/withheld"],
        "violations": [
            "tools/unlinked_record/refused",
            "tools/unknown_tool/refused",
            "tools/violations/stopped",
        ],
        "pending": [],
    }
    for name, rows in expected.items():
        world.wait(flow.run_id, name)
        assert world.guardrails(flow.run_id, name) == rows
        spans = [s for s in world.spans(flow.run_id, name) if s.name == "guardrail"]
        fields = ("place", "rule", "action")
        assert ["/".join(s.attributes[f] for f in fields) for s in spans] == rows


def test_an_unexpected_error_goes_to_a_person(flow: Flow) -> None:
    """The worker does not know this case, though the service does."""
    world = flow.world
    view = world.wait(flow.run_id, "unknown-to-worker")
    assert (view.state, view.cause) == ("in_review", "workflow_error")
    assert view.error is not None
    assert "case-unknown-to-worker" in view.error
    assert view.proposed_candidate_id is None
    # Nobody knows what is at stake, so this needs a senior approver; rejecting is possible.
    with pytest.raises(PermissionDenied):
        world.decide(view, REJECT)
    world.decide(view, REJECT, world.senior)
    assert world.wait(flow.run_id, "unknown-to-worker", "closed_rejected")


def test_cancelling_during_a_call_stops_the_case(flow: Flow) -> None:
    world, name = flow.world, "cancelled"
    wait_until(lambda: "system2" in world.requests(name), "the first of two turns")
    world.service.cancel_case(actor=world.operator, run_id=flow.run_id, case_id=f"case-{name}")
    before = world.view(flow.run_id, name)
    (world.folder / f"release-{name}").touch()
    world.wait_success(case_target(flow.run_id, name))
    case = world.row(store.cases, run_id=flow.run_id, case_id=f"case-{name}")
    assert case["state"] == "cancelled"
    assert (case["proposal"], case["error"], case["active_ms"]) == (None, None, before.active_ms)
    assert world.rows(store.review_items, case_id=f"case-{name}") == []
    assert world.requests(name) == ["system1", "system2"]
    assert world.actions(case_target(flow.run_id, name)) == [
        ("case.investigating", "system:worker"),
        ("case.cancelled", world.operator),
    ]
    # What was asked is still accounted for.
    assert world.view(flow.run_id, name).cost_nusd == JEV_COST + SYSTEM2_COST


def test_a_cancelled_case_is_not_tried_again(flow: Flow) -> None:
    """A call that failed would be repeated, but nobody needs its answer any more."""
    world, name = flow.world, "cancelled-retry"
    wait_until(lambda: "system2" in world.requests(name), "the call that will fail")
    world.service.cancel_case(actor=world.operator, run_id=flow.run_id, case_id=f"case-{name}")
    (world.folder / f"release-{name}").touch()
    world.wait_success(case_target(flow.run_id, name))
    assert world.view(flow.run_id, name).state == "cancelled"
    assert world.requests(name) == ["system1", "system2"]


def test_everything_is_stored_without_langfuse(flow: Flow) -> None:
    """AC-8."""
    world = flow.world
    view = world.wait(flow.run_id, "pending")
    wait_until(lambda: len(world.scores(view)) == 2, "the scores")
    assert dict(world.scores(view)) == {"escalated": True, "check_passed": True}
    not_escalated = world.wait(flow.run_id, "sure-pending")
    assert world.scores(not_escalated) == [("escalated", False)]
    failed = world.wait(flow.run_id, "pending-check-fails")
    wait_until(lambda: len(world.scores(failed)) == 2, "the scores")
    assert dict(world.scores(failed)) == {"escalated": True, "check_passed": False}
    unchecked = world.wait(flow.run_id, "pending-check-down")
    world.wait_success(case_target(flow.run_id, "pending-check-down"))
    assert world.scores(unchecked) == [("escalated", True)]

    spans = world.spans(flow.run_id, "pending")
    generations = [span for span in spans if "attempt_id" in span.attributes]
    assert sum(span.attributes["cost_nusd"] for span in generations) == view.cost_nusd
    assert {span.trace_id for span in spans if span.scope == "recon"} == {view.trace_id}
    engine = open_store(world.settings.telemetry_db_path)
    status = read_status(engine)
    engine.dispose()
    assert status.failed_writes == 0
    # Stored, and waiting for a sender that this machine does not have.
    assert status.span_states["pending"] > 0
    assert status.score_states["pending"] > 0


def test_a_person_replaces_the_proposal(flow: Flow) -> None:
    """AC-18."""
    world = flow.world
    view = world.wait(flow.run_id, "high")
    first, second = candidate_ids("high", "refund_too_low")
    choice = Decision(kind="replace", candidate_id=second)
    with pytest.raises(PermissionDenied) as refused:
        world.decide(view, choice)
    assert refused.value.code == "needs_senior"
    with pytest.raises(store.InvalidDecision):
        world.decide(view, Decision(kind="replace", candidate_id="c-000000000000"), world.senior)
    with pytest.raises(store.InvalidDecision):
        world.decide(view, replace_with("sure-short", "refund_too_low"), world.senior)
    item = world.decide(view, choice, world.senior)
    done = world.wait(flow.run_id, "high", "posted")
    assert done.review_item_id is None
    row = world.row(store.ledger, case_id="case-high")
    assert (row["candidate_id"], row["proposed_candidate_id"]) == (second, first)
    assert (row["decided_by"], row["review_item_id"]) == (world.senior, item)
    world.wait_success(decision_workflow_id(item))
    assert ("person_agreed", False) in world.scores(done)


def test_a_posted_case_is_not_started_again(flow: Flow) -> None:
    """AC-39, and one open case for each book."""
    world = flow.world
    view = world.wait(flow.run_id, "sure-short")
    item = world.decide(view)
    done = world.wait(flow.run_id, "sure-short", "posted")
    world.wait_success(decision_workflow_id(item))
    assert ("person_agreed", True) in world.scores(done)
    client = world.make_client("late")
    for name, why in (("sure-short", "posted"), ("recovers", "open")):
        world.wait(flow.run_id, name)
        again = world.service.start_run(actor=world.operator, case_ids=[f"case-{name}"])
        assert (again.queued, again.skipped) == ((), {f"case-{name}": why})
        refused = world.service.start_investigation(
            token=world.tokens[client], interface="mcp", case_id=f"case-{name}", request_key=name
        )
        assert (refused.refused, refused.state) == (why, None)
        with pytest.raises(store.NotFound):
            world.view(refused.handle, name)
    assert len(world.rows(store.ledger, case_id="case-sure-short")) == 1


def test_an_outside_investigation(flow: Flow) -> None:
    """Section 7: a client follows its case, without text, and its owner cannot decide it."""
    world, service = flow.world, flow.world.service
    client = world.make_client("agent")
    access = {"token": world.tokens[client], "interface": "mcp"}
    started = service.start_investigation(**access, case_id="case-outside", request_key="r-1")
    assert (started.refused, started.case_id) == (None, "case-outside")
    assert started.state in ("queued", "investigating")
    found = service.get_investigation(**access, handle=started.handle, timeout=60)
    assert (found.state, found.check, found.reasons) == (
        "in_review",
        "passed",
        ("low_confidence",),
    )
    assert found.candidate is not None
    assert found.candidate.id == candidate_id("outside", "refund_too_low")
    assert found.cost_nusd == 3 * JEV_COST + 2 * SYSTEM2_COST
    text = repr(found)
    for marker in (NOTE_MARKER, TEXT_MARKER, EXPLANATION):
        assert marker not in text
    run = world.row(store.runs, id=started.handle)
    assert (run["kind"], run["client_id"]) == ("outside", client)
    assert run["started_by"] == f"client:{client}"
    assert {row["client_id"] for row in world.rows(store.attempts, run_id=run["id"])} == {client}
    view = world.view(started.handle, "outside")
    with pytest.raises(PermissionDenied):
        world.decide(view, actor=world.owner)
    world.decide(view)
    world.wait(started.handle, "outside", "posted")
    assert service.get_investigation(**access, handle=started.handle).state == "posted"


def test_evaluation_runs_have_their_own_book_and_arms(flow: Flow) -> None:
    """Section 10."""
    world = flow.world
    snapshot = world.settings.snapshot()

    def start(name: str, book_id: int, **more: Any) -> str:  # noqa: ANN401
        return world.service.start_evaluation(
            case_ids=[f"case-{name}"], snapshot=snapshot, book_id=book_id, **more
        ).run_id

    with pytest.raises(store.NotFound):  # the caller opens the book
        start("arm-1", 100, arm="system1")
    with store.write_session(world.engine) as session:
        book = store.open_book(session, actor="cli:local")
        store.open_book(session, actor="cli:local")
    one = start("arm-1", book, arm="system1", repeat=2, split="test", manifest_hash="m")
    two = start("arm-2", book, arm="system2")
    both = start("arm-both", book)
    down = start("pending-s1-down", book, arm="system1")
    run = world.row(store.runs, id=one)
    assert (run["kind"], run["book_id"], run["started_by"]) == ("evaluation", book, "cli:local")
    assert (run["arm"], run["repeat"], run["split"]) == ("system1", 2, "test")
    assert run["manifest_hash"] == "m"

    first = world.wait(one, "arm-1")
    assert (first.cause, [a.purpose for a in first.attempts]) == ("approval", ["system1"])
    assert first.reasons == ("low_confidence",)
    assert first.proposed_candidate_id == candidate_id("arm-1", "refund_too_low")
    # Nothing from Jev: its hostile tool text is neither screened nor a reason.
    second = world.wait(two, "arm-2")
    assert (second.cause, [a.purpose for a in second.attempts]) == ("approval", ["system2"] * 2)
    assert second.reasons == ()
    assert world.guardrails(two, "arm-2") == []
    third = world.wait(both, "arm-both")
    assert [a.purpose for a in third.attempts] == ["system1", "system2", "check"]
    # Without an answer this arm has nothing to propose.
    silent = world.wait(down, "pending-s1-down")
    assert (silent.cause, silent.proposed_candidate_id) == ("s1_unavailable", None)
    assert [(a.purpose, a.status) for a in silent.attempts] == [("system1", "failed")] * 4


def test_a_missing_recording_is_not_a_provider_that_is_down(flow: Flow) -> None:
    """The run is in replay mode, and there are no recordings."""
    world = flow.world
    with store.write_session(world.engine) as session:
        book = store.open_book(session, actor="cli:local")
    run_id = world.service.start_evaluation(
        case_ids=["case-no-recording"],
        snapshot=world.settings.snapshot().model_copy(update={"mode": "replay"}),
        book_id=book,
        repeat=2,
    ).run_id
    view = world.wait(run_id, "no-recording")
    assert (view.cause, view.reasons, view.attempts) == ("workflow_error", (), ())
    assert view.error is not None
    assert "no recording" in view.error
    assert "repeat 2" in view.error


def test_a_run_keeps_the_model_it_was_started_with(flow: Flow) -> None:
    world = flow.world
    with store.write_session(world.engine) as session:
        store.open_book(session, actor="cli:local")
    run_id = world.start("high", model="mistralai/mistral-5-flash", effort="high")
    view = world.wait(run_id, "high")
    assert (view.model, view.effort) == ("mistralai/mistral-5-flash", "high")
    asked = [a.model for a in view.attempts if a.purpose == "system2"]
    assert asked == ["mistralai/mistral-5-flash"]
    snapshot = world.row(store.runs, id=run_id)["snapshot"]["system2"]
    assert (snapshot["provider"], snapshot["case_cost_nusd"]) == ("mistral/zdr", 50_000_000)


def test_no_text_of_a_case_is_in_the_audit_log(flow: Flow) -> None:
    world = flow.world
    text = json.dumps(world.rows(store.audit))
    for marker in (NOTE_MARKER, TEXT_MARKER, HOSTILE, EXPLANATION):
        assert marker not in text
