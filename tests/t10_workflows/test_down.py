"""Decisions made while no worker runs: races, refused postings, and work that nobody queued."""

import threading
from collections.abc import Callable
from dataclasses import dataclass

import pytest
import sqlalchemy as sa
from t10_cases import SHORT_CENTS, candidate_id
from t10_support import APPROVE, REJECT, World, case_target, replace_with, wait_until

from recon import identity, store
from recon.domain import Decision, decision_workflow_id
from recon.permissions import PermissionDenied

pytestmark = pytest.mark.integration

ROUNDS = 12
CANCEL_RACES = tuple(f"cancel-{number}" for number in range(ROUNDS))
VERDICT_RACES = tuple(f"verdict-{number}" for number in range(ROUNDS))
LIMITED = tuple(f"limited-{number}" for number in range(8))
FITTING = 5
VOIDED = ("disabled", "demoted", "broken")
UNSAVED = ("start-1", "start-2", "start-3")
OTHERS = ("replaced", "nothing-owed", "already", "unqueued", "cancelled-queued")
type Outcome = str | None  # the state that a refusal names, or nothing


def race(*actions: Callable[[], object]) -> list[Outcome]:
    """Run the actions at the same moment; gives what each was refused with."""
    barrier = threading.Barrier(len(actions))
    outcomes: list[Outcome] = ["did not finish"] * len(actions)

    def run(number: int, action: Callable[[], object]) -> None:
        barrier.wait()
        try:
            action()
        except store.StateConflict as conflict:
            outcomes[number] = conflict.state
        else:
            outcomes[number] = None

    threads = [threading.Thread(target=run, args=one) for one in enumerate(actions)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return outcomes


@dataclass(frozen=True)
class Down:
    """The world once a worker has caught up."""

    world: World
    items: dict[str, str]
    cancel_races: dict[str, list[Outcome]]
    verdict_races: dict[str, list[Outcome]]
    unsaved_run: str


@pytest.fixture(scope="module")
def down(worlds: Callable[..., World]) -> Down:
    """Decide everything without a worker, then start one and wait until nothing is left."""
    names = CANCEL_RACES + VERDICT_RACES + LIMITED + VOIDED + UNSAVED + OTHERS
    world = worlds(*names)
    service = world.service
    first = (
        CANCEL_RACES + VERDICT_RACES + VOIDED + OTHERS[:-1]
    )  # the last one is cancelled before its start
    items = world.in_review(*first)

    def decide(name: str, decision: Decision = APPROVE, actor: str | None = None) -> None:
        service.decide(actor=actor or world.approver, review_item_id=items[name], decision=decision)

    cancel_races = {}
    for name in CANCEL_RACES:
        run_id = world.row(store.cases, case_id=f"case-{name}")["run_id"]
        cancel_races[name] = race(
            lambda run_id=run_id, name=name: service.cancel_case(
                actor=world.operator, run_id=run_id, case_id=f"case-{name}"
            ),
            lambda name=name: decide(name),
        )
    verdict_races = {
        name: race(
            lambda name=name: decide(name),
            lambda name=name: decide(name, REJECT, world.second_approver),
        )
        for name in VERDICT_RACES
    }

    decide("replaced", replace_with("replaced", "fee_retained_correctly"))
    decide("nothing-owed", replace_with("nothing-owed", "insufficient_evidence"))
    decide("already")
    ledger_row = {
        "book_id": 1,
        "case_id": "case-already",
        "run_id": "earlier",
        "review_item_id": "earlier",
        "candidate_id": candidate_id("already", "refund_too_low"),
        "correction_type": "refund_too_low",
        "amount_cents": 1,
        "decided_by": world.approver,
        "posted_at": 1,
    }
    world.write(sa.insert(store.ledger).values(**ledger_row))
    world.save_decision(items["unqueued"])

    decide("disabled", actor=world.leaver)
    decide("demoted", actor=world.mover)
    decide("broken")
    world.write(
        sa.update(store.cases).where(store.cases.c.case_id == "case-broken").values(facts={})
    )
    service.open_book(actor=world.operator)
    limits = {"book_limit_cents": FITTING * SHORT_CENTS}
    limited = world.settings.model_copy(
        update={"limits": world.settings.limits.model_copy(update=limits)}
    )
    items |= world.in_review(*LIMITED, snapshot=limited.snapshot())
    for name in LIMITED:
        decide(name, actor=world.senior)

    queued = world.start("cancelled-queued")
    service.cancel_case(actor=world.operator, run_id=queued, case_id="case-cancelled-queued")
    unsaved_run = world.save_start(*UNSAVED)
    with store.write_session(world.engine) as session:
        leaver, mover = (one.removeprefix("user:") for one in (world.leaver, world.mover))
        identity.disable_user(session, user_id=leaver, actor=world.admin)
        identity.change_role(session, user_id=mover, role="operator", actor=world.admin)
    return Down(world, items, cancel_races, verdict_races, unsaved_run)


@pytest.fixture(scope="module")
def caught_up(down: Down) -> Down:
    """Start the worker, and wait until it has done all of it."""
    world = down.world
    world.start_worker()

    def nothing_left() -> bool:
        left = ("queued", "investigating", "decision_queued")
        return not any(row["state"] in left for row in world.rows(store.cases))

    wait_until(nothing_left, "the worker to catch up")
    return down


def state_of(world: World, name: str) -> str:
    """The state of a case that has one run."""
    return str(world.row(store.cases, case_id=f"case-{name}")["state"])


def test_cancel_against_decide_has_one_winner(caught_up: Down) -> None:
    """AC-38."""
    world = caught_up.world
    for name, (cancelled, decided) in caught_up.cancel_races.items():
        assert (cancelled is None) != (decided is None), name
        posted = len(world.rows(store.ledger, case_id=f"case-{name}"))
        if cancelled is None:
            assert (decided, state_of(world, name), posted) == ("cancelled", "cancelled", 0)
        else:
            assert (cancelled, state_of(world, name), posted) == ("decision_queued", "posted", 1)


def test_approve_against_reject_has_one_outcome(caught_up: Down) -> None:
    """AC-7."""
    world = caught_up.world
    for name, (approved, rejected) in caught_up.verdict_races.items():
        assert sorted([approved, rejected], key=str) == [None, "decision_queued"], name
        kind, state = ("approve", "posted") if approved is None else ("reject", "closed_rejected")
        assert state_of(world, name) == state
        decision = world.row(store.decisions, review_item_id=caught_up.items[name])
        assert (decision["kind"], decision["status"]) == (kind, "done")


def test_parallel_postings_never_pass_the_book_limit(caught_up: Down) -> None:
    """AC-40. The limit is the one in the run's snapshot, and it can be reached exactly."""
    world = caught_up.world
    rows = world.rows(store.ledger, book_id=2)
    assert len(rows) == FITTING
    assert sum(row["amount_cents"] for row in rows) == FITTING * SHORT_CENTS
    refused = {name for name in LIMITED if state_of(world, name) == "in_review"}
    assert len(refused) == len(LIMITED) - FITTING
    for name in refused:
        old = world.row(store.decisions, review_item_id=caught_up.items[name])
        assert (old["status"], old["void_reason"]) == ("void", "book_limit")


def test_a_book_limit_item_is_decided_again_and_refused_again(caught_up: Down) -> None:
    world = caught_up.world
    name = next(name for name in LIMITED if state_of(world, name) == "in_review")
    run_id = world.row(store.cases, case_id=f"case-{name}")["run_id"]
    view = world.view(run_id, name)
    assert view.cause == "book_limit"
    with pytest.raises(PermissionDenied) as refused:
        world.decide(view)
    assert refused.value.code == "needs_senior"
    item = world.decide(view, actor=world.senior)
    wait_until(
        lambda: world.row(store.decisions, review_item_id=item)["status"] == "void",
        "the second refusal",
    )
    assert world.view(run_id, name).cause == "book_limit"
    assert len(world.rows(store.ledger, book_id=2)) == FITTING


@pytest.mark.parametrize(
    ("name", "reason"),
    [("disabled", "inactive"), ("demoted", "role"), ("broken", "workflow_error")],
)
def test_a_refused_posting_goes_back_to_a_person(caught_up: Down, name: str, reason: str) -> None:
    """AC-4 and AC-40, and the last row of the failure table."""
    world, item = caught_up.world, caught_up.items[name]
    decision = world.row(store.decisions, review_item_id=item)
    assert (decision["status"], decision["void_reason"]) == ("void", reason)
    new = world.row(store.review_items, previous_item_id=item)
    assert (new["status"], new["cause"]) == ("open", reason)
    assert new["proposed_candidate_id"] == candidate_id(name, "refund_too_low")
    assert world.rows(store.ledger, case_id=f"case-{name}") == []
    target = decision_workflow_id(item)
    assert world.actions(target) == [("decision.void", "system:worker")]
    assert world.row(store.audit, target=target)["detail"] == {"reason": reason}
    error = world.row(store.cases, case_id=f"case-{name}")["error"]
    assert (error is not None) == (reason == "workflow_error")


@pytest.mark.parametrize("name", ["disabled", "demoted"])
def test_another_approver_can_decide_after_a_refusal(caught_up: Down, name: str) -> None:
    world = caught_up.world
    run_id = world.row(store.cases, case_id=f"case-{name}")["run_id"]
    if state_of(world, name) == "in_review":
        world.decide(world.view(run_id, name))
    assert world.wait(run_id, name, "posted").state == "posted"
    assert world.row(store.ledger, case_id=f"case-{name}")["decided_by"] == world.approver


def test_a_replacement_that_moves_no_money_leaves_the_ledger_alone(caught_up: Down) -> None:
    world = caught_up.world
    for name, chosen in (
        ("replaced", "fee_retained_correctly"),
        ("nothing-owed", "insufficient_evidence"),
    ):
        case = world.row(store.cases, case_id=f"case-{name}")
        assert case["state"] == "closed_no_correction"
        assert case["final_candidate_id"] == candidate_id(name, chosen)
        assert not case["closed_without_person"]
        assert world.rows(store.ledger, case_id=f"case-{name}") == []


def test_a_case_that_is_in_the_ledger_is_not_posted_again(caught_up: Down) -> None:
    world = caught_up.world
    assert state_of(world, "already") == "already_posted"
    assert world.row(store.ledger, case_id="case-already")["run_id"] == "earlier"


def test_work_saved_by_a_dead_console_is_done_at_start(caught_up: Down) -> None:
    """AC-41, on a data folder where no worker has ever run."""
    world = caught_up.world
    assert state_of(world, "unqueued") == "posted"
    for name in UNSAVED:
        assert state_of(world, name) == "in_review"
        world.wait_success(case_target(caught_up.unsaved_run, name))
        assert world.row(store.cases, case_id=f"case-{name}")["workflow_queued_at"] is not None


def test_a_case_cancelled_before_its_start_is_never_looked_at(caught_up: Down) -> None:
    world = caught_up.world
    case = world.row(store.cases, case_id="case-cancelled-queued")
    assert (case["state"], case["facts"]) == ("cancelled", None)
    assert world.requests("cancelled-queued") == []


def test_every_ledger_row_has_a_permitted_decision(caught_up: Down) -> None:
    """AC-4."""
    world = caught_up.world
    rows = [row for row in world.rows(store.ledger) if row["run_id"] != "earlier"]
    assert len(rows) > FITTING
    for row in rows:
        decision = world.row(store.decisions, review_item_id=row["review_item_id"])
        assert (decision["status"], decision["kind"]) == ("done", "approve")
        assert row["decided_by"] == decision["decided_by"]
        assert row["decided_by"] in (world.approver, world.senior)
