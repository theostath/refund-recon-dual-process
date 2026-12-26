"""A worker killed in the middle of System 2, and restarted much later with other settings."""

import json
import os
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass

import pytest
import sqlalchemy as sa
from t10_support import World, case_target, wait_until

from recon import store
from recon.domain import decision_workflow_id
from recon.service import CaseView
from recon.telemetry import start_telemetry

pytestmark = pytest.mark.integration

GAP_SECONDS = 600  # the limit on active time is 300


@dataclass(frozen=True)
class Recovered:
    """The world after the case was posted."""

    world: World
    run_id: str
    review: CaseView
    posted: CaseView
    waiting_run: str


@pytest.fixture(scope="module")
def recovered(worlds: Callable[..., World]) -> Iterator[Recovered]:
    """Kill during the second turn, change every threshold, restart ten minutes later, approve."""
    world = worlds("killed", "after-the-kill")
    # The console traces too, so the trace begins where the case does.
    console = start_telemetry(world.settings)
    try:
        run_id = world.start("killed")
        first = world.start_worker()
        wait_until(lambda: world.requests("killed").count("system2") == 2, "the second turn")
        assert world.guardrails(run_id, "killed") == ["tools/unlinked_record/refused"]
        first.kill()

        # DBOS has its tables now, so this start is queued at once. Forget that it was.
        waiting_run = world.start("after-the-kill")
        world.write(
            sa.update(store.cases)
            .where(store.cases.c.run_id == waiting_run)
            .values(workflow_queued_at=None)
        )
        # With these, System 1 alone would settle the case, and no check would ever pass.
        changed = world.changes | {
            "thresholds": {"confidence": 0, "check": 1, "suspected_instruction": 0},
            "limits": {"provider_failures": 1000, "tool_turns": 0, "high_value_cents": 1},
        }
        world.start_worker(settings=changed, later_seconds=GAP_SECONDS)
        review = world.wait(run_id, "killed", "in_review")
        world.decide(review)
        posted = world.wait(run_id, "killed", "posted")
        world.wait(waiting_run, "after-the-kill", "in_review")
        yield Recovered(world, run_id, review, posted, waiting_run)
    finally:
        console.close()


def test_the_route_is_that_of_the_first_settings(recovered: Recovered) -> None:
    """AC-21."""
    assert recovered.review.reasons == ("low_confidence",)
    assert recovered.review.cause == "approval"
    case = recovered.world.row(store.cases, run_id=recovered.run_id)
    assert case["check_result"]["status"] == "passed"


def test_a_gap_longer_than_the_time_limit_does_not_count(recovered: Recovered) -> None:
    """AC-26."""
    lost, resumed = [a for a in recovered.posted.attempts if (a.purpose, a.turn) == ("system2", 1)]
    rows = recovered.world.rows(store.attempts, run_id=recovered.run_id)
    started = {row["id"]: row["started_at"] for row in rows}
    assert started[resumed.id] - started[lost.id] >= GAP_SECONDS * 1000
    assert recovered.review.active_ms < GAP_SECONDS * 1000 / 2
    assert "time/case_active_seconds/stopped" not in recovered.world.guardrails(
        recovered.run_id, "killed"
    )


def test_a_kill_costs_one_attempt_and_nothing_else(recovered: Recovered) -> None:
    calls = Counter((a.purpose, a.turn, a.status) for a in recovered.posted.attempts)
    assert calls == {
        ("system1", 0, "completed"): 1,
        ("system2", 0, "completed"): 1,
        ("system2", 1, "started"): 1,
        ("system2", 1, "completed"): 1,
        ("check", 1, "completed"): 1,
    }
    assert recovered.posted.unknown_costs == 1
    assert len(recovered.world.rows(store.ledger)) == 1


def test_a_replay_does_not_repeat_guardrail_rows_or_scores(recovered: Recovered) -> None:
    world = recovered.world
    assert world.guardrails(recovered.run_id, "killed") == ["tools/unlinked_record/refused"]
    spans = [span for span in world.spans(recovered.run_id, "killed") if span.name == "guardrail"]
    assert [span.attributes["rule"] for span in spans] == ["unlinked_record"]
    wait_until(lambda: len(set(world.scores(recovered.posted))) == 3, "the scores")
    assert set(world.scores(recovered.posted)) == {
        ("escalated", True),
        ("check_passed", True),
        ("person_agreed", True),
    }


def test_the_trace_begins_in_the_console_and_ends_with_the_posting(recovered: Recovered) -> None:
    """AC-10."""
    spans = recovered.world.spans(recovered.run_id, "killed")
    ours = [span for span in spans if span.scope == "recon"]
    assert {span.trace_id for span in ours} == {recovered.posted.trace_id}
    assert {"case.start", "case.decide", "case.post"} <= {span.name for span in ours}
    pids = {span.attributes["process_id"] for span in ours}
    assert pids == {os.getpid(), *(worker.pid for worker in recovered.world.workers)}
    # DBOS's own spans are found by workflow ID, which our spans carry.
    item = recovered.world.row(store.review_items, run_id=recovered.run_id)["id"]
    linked = {span.attributes.get("operationUUID") for span in spans if span.scope != "recon"}
    assert linked == {case_target(recovered.run_id, "killed"), decision_workflow_id(item)}
    text = json.dumps([span.attributes for span in spans])
    assert recovered.world.operator not in text
    assert recovered.world.approver not in text


def test_a_start_that_dbos_has_already_is_not_run_twice(recovered: Recovered) -> None:
    world, run_id = recovered.world, recovered.waiting_run
    target = case_target(run_id, "after-the-kill")
    world.wait_success(target)
    assert [action for action, _ in world.actions(target)] == [
        "case.investigating",
        "case.in_review",
    ]
    assert world.requests("after-the-kill") == ["system1"]
    assert world.row(store.cases, run_id=run_id)["workflow_queued_at"] is not None
