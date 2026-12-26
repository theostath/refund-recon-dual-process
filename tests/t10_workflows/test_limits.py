"""Trouble that is shared by a whole worker: a paused provider, slow calls, forgotten work."""

from collections.abc import Callable
from dataclasses import dataclass

import pytest
from t10_support import World, wait_until

from recon import store

pytestmark = pytest.mark.integration

PAUSE_SECONDS = 2


@dataclass(frozen=True)
class Running:
    """A world whose worker looks for forgotten work several times a second."""

    world: World
    run_id: str


@pytest.fixture(scope="module")
def running(worlds: Callable[..., World]) -> Running:
    """Two failures in a row pause a provider, and a call may take one second."""
    world = worlds(
        "paused",
        "slow",
        "swept-start",
        "swept-decision",
        limits={
            "provider_failures": 2,
            "provider_pause_seconds": PAUSE_SECONDS,
            "call_timeout_seconds": 1,
            "model_attempts": 3,  # as many as the paused case makes: the wait is not one
        },
    )
    world.start_worker(queue_seconds=0.3)
    run_id = world.start("paused")
    # One at a time: a pause holds up every case.
    world.wait(run_id, "paused", "in_review")
    return Running(world, run_id)


def test_a_paused_provider_makes_the_case_wait(running: Running) -> None:
    """Section 5: the case waits out the pause, which uses up none of its attempts or time."""
    world, run_id = running.world, running.run_id
    view = world.view(run_id, "paused")
    assert view.cause == "approval"
    tries = [a for a in view.attempts if a.purpose == "system2"]
    assert [a.status for a in tries] == ["failed", "failed", "completed"]
    assert world.guardrails(run_id, "paused") == ["provider/provider_failures/paused"]
    rows = {row["id"]: row for row in world.rows(store.attempts, run_id=run_id)}
    waited = rows[tries[2].id]["started_at"] - rows[tries[1].id]["finished_at"]
    assert waited >= PAUSE_SECONDS * 1000 - 100
    audit = [row["at"] for row in world.rows(store.audit) if "case-paused" in row["target"]]
    assert 0 < view.active_ms <= audit[-1] - audit[0] - waited + 100


def test_a_call_over_its_time_leaves_a_row_and_a_span(running: Running) -> None:
    world = running.world
    run_id = world.start("slow")
    view = world.wait(run_id, "slow", "in_review")
    tries = [(a.purpose, a.status) for a in view.attempts]
    assert tries == [
        ("system1", "failed"),
        ("system1", "completed"),
        ("system2", "failed"),
        ("system2", "completed"),
        ("check", "completed"),
    ]
    # The refused connection was quick and is no such event.
    expected = "time/call_timeout_seconds/stopped"
    assert world.guardrails(run_id, "slow") == [expected]
    spans = [span for span in world.spans(run_id, "slow") if span.name == "guardrail"]
    fields = ("place", "rule", "action")
    assert ["/".join(s.attributes[name] for name in fields) for s in spans] == [expected]
    # Failed attempts are active time.
    assert view.active_ms >= 1000


def test_forgotten_work_is_queued_while_the_worker_runs(running: Running) -> None:
    """AC-41."""
    world = running.world
    run_id = world.save_start("swept-start")
    items = world.in_review("swept-decision")
    world.save_decision(items["swept-decision"])
    assert world.wait(run_id, "swept-start", "in_review").cause == "approval"
    wait_until(lambda: world.rows(store.ledger, case_id="case-swept-decision"), "the posting")
    assert world.row(store.decisions)["workflow_queued_at"] is not None
