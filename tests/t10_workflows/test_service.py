"""The service without a worker: permissions, audit rows, conflicts and the limits of clients."""

import threading
from collections.abc import Callable
from typing import Any

import pytest
import sqlalchemy as sa
from t10_cases import make_case
from t10_support import APPROVE, REJECT, World, case_target

from recon import clients, store
from recon.domain import outside_run_id
from recon.models import InvalidCall
from recon.permissions import PermissionDenied
from recon.service import ClientLimit, RequestMismatch, Service

DOLLAR = 1_000_000_000
DAILY = DOLLAR // 4
RESERVE = DOLLAR // 20


def refusal(action: Callable[[], object]) -> str | None:
    """The code an action is refused with, or `None`."""
    try:
        action()
    except PermissionDenied as error:
        return error.code
    return None


def test_only_an_operator_starts_cancels_opens_and_arms(world: World) -> None:
    service = world.service
    actions: dict[str, Callable[[str], object]] = {
        "start": lambda actor: service.start_run(actor=actor, case_ids=["case-one"]),
        "cancel": lambda actor: service.cancel_case(
            actor=actor,
            run_id=world.row(store.cases, case_id="case-one")["run_id"],
            case_id="case-one",
        ),
        "book": lambda actor: service.open_book(actor=actor),
        "arm": lambda actor: service.arm_crash_point(
            actor=actor, name="mid_model_call", case_id="case-one", system="system1"
        ),
    }
    before = len(world.rows(store.audit))
    world.in_review("one")
    changes = len(world.rows(store.audit))
    outsiders = (world.viewer, world.approver, world.senior, world.admin)
    for name, action in actions.items():
        for actor in (*outsiders, "cli:local", "agent:system2", "system:worker", "client:x"):
            assert refusal(lambda action=action, actor=actor: action(actor)) == "role", name
        assert refusal(lambda action=action: action("user:nobody")) == "inactive"
    assert len(world.rows(store.audit)) == changes > before
    for name in ("cancel", "start", "book", "arm"):
        assert refusal(lambda name=name: actions[name](world.operator)) is None


def test_a_decision_needs_a_person_who_may_decide_it(world: World) -> None:
    items = world.in_review("one", "two", "three", "high")
    odd = world.in_review("four", reasons=("suspected_instruction",))

    def decide(actor: str, item: str) -> str | None:
        return refusal(
            lambda: world.service.decide(actor=actor, review_item_id=item, decision=REJECT)
        )

    for actor in (world.viewer, world.operator, world.admin, "agent:system2", "cli:local"):
        assert decide(actor, items["one"]) == "role"
    assert decide(world.approver, items["high"]) == "needs_senior"
    assert decide(world.approver, odd["four"]) == "needs_senior"
    assert world.rows(store.decisions) == []
    # The one who started the run, though an approver now, cannot decide it.
    world.write(
        sa.update(store.users)
        .where(store.users.c.id == world.operator.removeprefix("user:"))
        .values(role="approver")
    )
    assert decide(world.operator, items["one"]) == "own_run"
    assert decide(world.approver, items["one"]) is None
    assert decide(world.senior, items["high"]) is None
    with pytest.raises(store.NotFound):
        decide(world.approver, "no-such-item")


def test_every_change_is_audited_with_its_actor(world: World) -> None:
    run_id = world.start("clear", "one")
    world.service.cancel_case(actor=world.operator, run_id=run_id, case_id="case-one")
    items = world.in_review("two")
    world.service.decide(actor=world.approver, review_item_id=items["two"], decision=APPROVE)
    book = world.service.open_book(actor=world.operator)
    world.service.arm_crash_point(
        actor=world.operator, name="mid_model_call", case_id="case-three", system="system2"
    )
    assert world.actions(run_id) == [("run.start", world.operator)]
    assert world.actions(case_target(run_id, "one")) == [("case.cancelled", world.operator)]
    decided = world.row(store.cases, case_id="case-two")["run_id"]
    assert world.actions(case_target(decided, "two"))[-1] == (
        "case.decision_queued",
        world.approver,
    )
    assert world.actions(f"book:{book}") == [("book.open", world.operator)]
    assert world.actions("case-three") == [("crash_point.arm", world.operator)]


def test_conflicts_change_nothing(world: World) -> None:
    run_id = world.start("one", "two")
    world.service.cancel_case(actor=world.operator, run_id=run_id, case_id="case-one")
    items = world.in_review("three")
    world.service.decide(actor=world.approver, review_item_id=items["three"], decision=REJECT)
    changes = len(world.rows(store.audit))
    decided = world.row(store.cases, case_id="case-three")["run_id"]
    for wanted, action in (
        ("cancelled", lambda: _cancel(world, run_id, "one")),
        ("decision_queued", lambda: _cancel(world, decided, "three")),
        (
            "decision_queued",
            lambda: world.service.decide(
                actor=world.senior, review_item_id=items["three"], decision=APPROVE
            ),
        ),
    ):
        with pytest.raises(store.StateConflict) as conflict:
            action()
        assert conflict.value.state == wanted
    with pytest.raises(store.NotFound):
        _cancel(world, run_id, "three")
    assert len(world.rows(store.audit)) == changes
    assert world.row(store.decisions)["kind"] == "reject"


def _cancel(world: World, run_id: str, name: str) -> None:
    world.service.cancel_case(actor=world.operator, run_id=run_id, case_id=f"case-{name}")


def test_a_full_run_takes_every_case_that_is_free(world: World) -> None:
    world.in_review("three")
    started = world.service.start_run(actor=world.operator)
    everything = {f"case-{name}" for name in world.names}
    assert started.skipped == {"case-three": "open"}
    assert set(started.queued) == everything - {"case-three"}
    run = world.row(store.runs, id=started.run_id)
    assert (run["kind"], run["started_by"], run["client_id"]) == ("full", world.operator, None)
    view = world.view(started.run_id, "one")
    assert (view.state, view.reasons, view.attempts, view.active_ms) == ("queued", (), (), 0)
    assert (view.review_item_id, view.cause, view.error) == (None, None, None)


def test_a_run_saves_the_chosen_model_with_its_provider_and_limit(world: World) -> None:
    run_id = world.start("one", model="anthropic/claude-sonnet-5.6", effort="high")
    chosen = world.row(store.runs, id=run_id)["snapshot"]["system2"]
    assert (chosen["provider"], chosen["case_cost_nusd"], chosen["effort"]) == (
        "anthropic",
        300_000_000,
        "high",
    )
    for wrong in ({"model": "somebody/else"}, {"effort": "extreme"}):
        with pytest.raises(InvalidCall):
            world.start("two", **wrong)
    with pytest.raises(store.NotFound):
        world.start("not-a-case")
    assert len(world.rows(store.runs)) == 1


def test_the_default_model_also_gets_its_provider_and_limit(world: World) -> None:
    """`SYSTEM2__MODEL` alone would leave the provider and the limit of another model."""
    terra = world.settings.system2.model_copy(update={"model": "openai/gpt-6.1-terra"})
    settings = world.settings.model_copy(update={"system2": terra})
    service = Service(settings, cases=[make_case("one"), make_case("two")])
    client = world.make_client("agent")
    try:
        full = service.start_run(actor=world.operator, case_ids=["case-one"]).run_id
        outside = service.start_investigation(
            token=world.tokens[client], interface="mcp", case_id="case-two", request_key="r"
        ).handle
    finally:
        service.close()
    for run_id in (full, outside):
        chosen = world.row(store.runs, id=run_id)["snapshot"]["system2"]
        assert chosen["model"] == "openai/gpt-6.1-terra"
        assert (chosen["provider"], chosen["case_cost_nusd"]) == ("openai", 150_000_000)


def test_the_served_cases_are_the_default(world: World) -> None:
    service = Service(world.settings)
    try:
        started = service.start_run(actor=world.operator)
    finally:
        service.close()
    assert len(started.queued) == 70


@pytest.mark.parametrize(
    ("name", "system"),
    [
        ("no_such_point", "system1"),
        ("mid_model_call", None),
        ("mid_model_call", "system3"),
        ("after_ledger_commit_before_checkpoint", "system1"),
    ],
)
def test_a_crash_point_that_cannot_exist(world: World, name: str, system: str | None) -> None:
    with pytest.raises(ValueError, match="crash point"):
        world.service.arm_crash_point(
            actor=world.operator, name=name, case_id="case-one", system=system
        )
    with pytest.raises(store.NotFound):
        world.service.arm_crash_point(
            actor=world.operator, name="mid_model_call", case_id="case-x", system="system1"
        )
    assert world.rows(store.crash_points) == []


def test_looking_needs_an_account_and_waiting_ends(world: World) -> None:
    run_id = world.start("one")
    where = {"run_id": run_id, "case_id": "case-one"}
    assert refusal(lambda: world.service.get_case(actor="user:nobody", **where)) == "inactive"
    with pytest.raises(store.NotFound):
        world.service.get_case(actor=world.viewer, run_id=run_id, case_id="case-two")
    # Time runs out: the case is given as it is.
    late = world.service.get_case(actor=world.viewer, **where, until=("posted",), timeout=0.1)
    assert late.state == "queued"
    timer = threading.Timer(0.2, _cancel, (world, run_id, "one"))
    timer.start()
    ended = world.service.get_case(actor=world.viewer, **where, until=("cancelled",), timeout=30)
    timer.join()
    assert ended.state == "cancelled"


# Clients


def access(world: World, client: str) -> dict[str, Any]:
    """The arguments that say who is calling."""
    return {"token": world.tokens[client], "interface": "mcp"}


def investigate(world: World, client: str, name: str, key: str | None = None) -> str:
    """Start an investigation; gives its handle."""
    started = world.service.start_investigation(
        **access(world, client), case_id=f"case-{name}", request_key=key or name
    )
    assert started.refused is None
    return started.handle


def spend(world: World, client: str, cents_of_a_mill: int, run_id: str = "earlier") -> None:
    """Record what a client's calls have cost, in millionths of a dollar."""
    values = {
        "id": f"attempt-{run_id}-{cents_of_a_mill}",
        "workflow_id": "w",
        "purpose": "system2",
        "turn": 0,
        "revision": 0,
        "output_try": 0,
        "request_hash": f"{run_id}-{cents_of_a_mill}",
        "attempt_number": 1,
        "run_id": run_id,
        "process_id": 1,
        "mode": "live",
        "client_id": client,
        "status": "completed",
        "provider": "openrouter",
        "model": "m",
        "reserve_nusd": DOLLAR,
        "cost_nusd": cents_of_a_mill * 1000,
        "started_at": sa.func.unixepoch() * 1000,
    }
    world.write(sa.insert(store.attempts).values(**values))


def test_a_repeated_request_is_the_same_investigation(world: World) -> None:
    client = world.make_client("agent")
    handle = investigate(world, client, "one", "r-1")
    assert handle == outside_run_id("mcp", client, "r-1")
    investigate(world, client, "two")
    investigate(world, client, "three")
    # Recognised before the limits, which are reached now.
    assert investigate(world, client, "one", "r-1") == handle
    with pytest.raises(ClientLimit):
        investigate(world, client, "four")
    with pytest.raises(RequestMismatch):
        investigate(world, client, "two", "r-1")
    assert len(world.rows(store.runs)) == 3
    assert len(world.rows(store.client_requests)) == 3
    assert world.row(store.client_requests, run_id=handle)["reserve_nusd"] == RESERVE


def test_a_refused_start_is_remembered(world: World) -> None:
    client = world.make_client("agent")
    world.in_review("one")
    for name, why in (("one", "open"), ("nothing", "unknown")):
        for _ in range(2):
            found = world.service.start_investigation(
                **access(world, client), case_id=f"case-{name}", request_key=name
            )
            assert (found.refused, found.state, found.candidate) == (why, None, None)
            again = world.service.get_investigation(**access(world, client), handle=found.handle)
            assert again == found
        with pytest.raises(store.StateConflict):
            world.service.cancel_investigation(**access(world, client), handle=found.handle)
    assert [row["reserve_nusd"] for row in world.rows(store.client_requests)] == [0, 0]
    assert len(world.rows(store.runs)) == 1


def test_a_client_sees_and_cancels_only_its_own(world: World) -> None:
    mine, other = world.make_client("mine"), world.make_client("other")
    reader = world.make_client("reader", "investigations:read")
    handle = investigate(world, mine, "one")
    service = world.service
    for wrong in (
        lambda: service.get_investigation(**access(world, other), handle=handle),
        lambda: service.cancel_investigation(**access(world, other), handle=handle),
        lambda: service.get_investigation(**access(world, mine), handle="nothing"),
    ):
        with pytest.raises(store.NotFound) as refused:
            wrong()
        assert handle not in str(refused.value)
    own = service.start_investigation  # the scope to read does not start or cancel
    assert (
        refusal(lambda: own(**access(world, reader), case_id="case-two", request_key="r"))
        == refusal(lambda: service.cancel_investigation(**access(world, reader), handle=handle))
        == "scope"
    )
    with pytest.raises(clients.TokenRefused):
        service.get_investigation(token=world.tokens[mine], interface="a2a", handle=handle)

    found = service.get_investigation(**access(world, mine), handle=handle, timeout=0.05)
    assert (found.state, found.cost_nusd, found.unknown_costs) == ("queued", 0, 0)
    service.cancel_investigation(**access(world, mine), handle=handle)
    assert service.get_investigation(**access(world, mine), handle=handle).state == "cancelled"
    assert world.actions(case_target(handle, "one")) == [("case.cancelled", f"client:{mine}")]
    with pytest.raises(store.StateConflict):
        service.cancel_investigation(**access(world, mine), handle=handle)


def test_an_owner_who_is_no_operator_any_more(world: World) -> None:
    client = world.make_client("agent")
    world.write(
        sa.update(store.users)
        .where(store.users.c.id == world.owner.removeprefix("user:"))
        .values(role="viewer")
    )
    assert refusal(lambda: investigate(world, client, "one")) == "role"
    assert world.rows(store.runs) == []


def test_parallel_starts_keep_to_three_at_a_time(world: World) -> None:
    client = world.make_client("agent")
    barrier = threading.Barrier(5)
    refused: list[str] = []

    def start(name: str) -> None:
        barrier.wait()
        try:
            investigate(world, client, name)
        except ClientLimit as error:
            refused.append(error.limit)

    names = ("one", "two", "three", "four", "five")
    threads = [threading.Thread(target=start, args=(name,)) for name in names]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert refused == ["active", "active"]
    assert len(world.rows(store.cases, state="queued")) == 3
    # Another client has its own limit.
    free = next(n for n in names if not world.rows(store.cases, case_id=f"case-{n}"))
    investigate(world, world.make_client("other"), free)


def test_ten_waiting_for_a_person_is_the_limit(world: World) -> None:
    client = world.make_client("agent")
    for number in range(10):
        with store.write_session(world.engine) as session:
            where = {"run_id": f"waiting-{number}", "case_id": f"case-{number}"}
            store.create_run(
                session,
                run_id=where["run_id"],
                kind="outside",
                started_by=f"client:{client}",
                client_id=client,
                snapshot=world.settings.snapshot(),
                case_ids=[where["case_id"]],
            )
            store.start_investigating(session, **where, actor="system:worker")
            store.send_to_review(
                session,
                **where,
                cause="approval",
                reasons=(),
                proposed_candidate_id=None,
                actor="system:worker",
            )
    with pytest.raises(ClientLimit) as refused:
        investigate(world, client, "one")
    assert refused.value.limit == "waiting"
    assert world.rows(store.client_requests) == []
    world.write(
        sa.update(store.cases).where(store.cases.c.run_id == "waiting-0").values(state="cancelled")
    )
    investigate(world, client, "one")


def test_five_cents_are_reserved_at_every_start(world: World) -> None:
    """Section 7: $0.25 a day, counting $0.05 for a case that runs and has not spent it."""
    client = world.make_client("agent")
    spend(world, client, 150_000)
    first = investigate(world, client, "one")  # 15 cents spent, 5 reserved
    investigate(world, client, "two")  # exactly 25 cents
    with pytest.raises(ClientLimit) as refused:
        investigate(world, client, "three")
    assert refused.value.limit == "daily"
    # The reserve covers the case's own calls, and ends with the case.
    spend(world, client, 10_000, run_id=first)
    with pytest.raises(ClientLimit):
        investigate(world, client, "three")
    world.service.cancel_investigation(**access(world, client), handle=first)
    with pytest.raises(ClientLimit):  # 15 + 1 + 5 + 5 cents
        investigate(world, client, "three")
    yesterday = store.attempts.c.started_at - 86_400_000
    world.write(
        sa.update(store.attempts)
        .where(store.attempts.c.run_id == first)
        .values(started_at=yesterday)
    )
    investigate(world, client, "three")
