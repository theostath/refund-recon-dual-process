"""The four crash points of section 4, each with a real worker that dies and one that takes over."""

from collections import Counter
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

import pytest
import sqlalchemy as sa
from t10_cases import SHORT_CENTS, candidate_id
from t10_support import World, case_target

from recon import store
from recon.domain import decision_workflow_id
from recon.service import CaseView
from recon.telemetry import StoredSpan

pytestmark = pytest.mark.integration

CASE = "crash"
LEDGER = "after_ledger_commit_before_checkpoint"
type Scenario = tuple[str, str | None]
MODEL_CRASHES: list[Scenario] = [
    (point, system)
    for point in ("mid_model_call", "after_response_before_save", "after_save_before_checkpoint")
    for system in ("system1", "system2")
]
# The second one runs without the ledger's unique key.
LEDGER_CRASHES: list[Scenario] = [(LEDGER, None), (LEDGER, "no unique key")]
ALL = MODEL_CRASHES + LEDGER_CRASHES
# The calls of the case: Jev, two turns, and the check. (purpose, turn)
CALLS = [("system1", 0), ("system2", 0), ("system2", 1), ("check", 1)]


@dataclass(frozen=True)
class AtCrash:
    """What the dead worker left behind."""

    exit_code: int
    pid: int
    requests: list[str]
    attempts: list[dict[str, Any]]
    crash_point: dict[str, Any]
    ledger_rows: int
    status: str | None
    steps: set[int]
    committed_steps: set[int]


@dataclass(frozen=True)
class Result:
    """A finished scenario."""

    crash: AtCrash
    second_pid: int
    view: CaseView
    requests: list[str]
    attempts: list[dict[str, Any]]
    ledger: list[dict[str, Any]]
    ledger_inserts: int
    ledger_indexes: set[str]
    items: list[dict[str, Any]]
    decisions: list[dict[str, Any]]
    audit: list[str]
    traceparent: str
    spans: list[StoredSpan]
    steps: set[int]


def left_behind(world: World, run_id: str, workflow_id: str) -> AtCrash:
    """Wait for the first worker to die, and look at the databases while nothing runs."""
    worker = world.workers[0]
    return AtCrash(
        exit_code=worker.exit_code(),
        pid=worker.pid,
        requests=world.requests(CASE),
        attempts=world.rows(store.attempts, run_id=run_id),
        crash_point=world.row(store.crash_points),
        ledger_rows=len(world.rows(store.ledger)),
        status=world.status(workflow_id),
        steps=world.steps(workflow_id),
        committed_steps=world.committed_steps(workflow_id),
    )


def play(world: World, scenario: Scenario) -> Result:
    """Crash one worker at the point, let another finish the case, and approve it."""
    point, system = scenario
    ledger = point == LEDGER
    if system == "no unique key":
        world.write(sa.text("DROP INDEX uq_ledger_book_case"))
    world.service.arm_crash_point(
        actor=world.operator, name=point, case_id=f"case-{CASE}", system=None if ledger else system
    )
    run_id = world.start(CASE)
    workflow_id = case_target(run_id, CASE)
    world.start_worker()
    if ledger:
        workflow_id = decision_workflow_id(world.decide(world.wait(run_id, CASE, "in_review")))
    crash = left_behind(world, run_id, workflow_id)
    second = world.start_worker()
    if not ledger:
        world.decide(world.wait(run_id, CASE, "in_review"))
    view = world.wait(run_id, CASE, "posted")
    item = world.row(store.review_items, run_id=run_id)["id"]
    world.wait_success(case_target(run_id, CASE))
    world.wait_success(decision_workflow_id(item))
    with world.engine.connect() as connection:
        inserts = connection.execute(
            sa.text("SELECT seq FROM sqlite_sequence WHERE name = 'ledger'")
        ).scalar_one()
    return Result(
        crash=crash,
        second_pid=second.pid,
        view=view,
        requests=world.requests(CASE),
        attempts=world.rows(store.attempts, run_id=run_id),
        ledger=world.rows(store.ledger),
        ledger_inserts=inserts,
        ledger_indexes={str(i["name"]) for i in sa.inspect(world.engine).get_indexes("ledger")},
        items=world.rows(store.review_items),
        decisions=world.rows(store.decisions),
        audit=[action for action, _ in world.actions(case_target(run_id, CASE))],
        traceparent=world.row(store.cases)["traceparent"],
        spans=world.spans(run_id, CASE),
        steps=world.steps(workflow_id),
    )


@pytest.fixture(scope="module")
def played(worlds: Callable[..., World]) -> Iterator[dict[Scenario, Future[Result]]]:
    """All scenarios, a few at a time, each on its own data folder."""
    folders = {scenario: worlds(CASE) for scenario in ALL}
    with ThreadPoolExecutor(max_workers=4) as pool:
        yield {scenario: pool.submit(play, folders[scenario], scenario) for scenario in ALL}


@pytest.fixture
def result(played: dict[Scenario, Future[Result]], request: pytest.FixtureRequest) -> Result:
    """The scenario of the test's parameter."""
    return played[request.param].result()


def key(attempt: dict[str, Any]) -> tuple[str, int]:
    """The call an attempt belongs to; this case has no revision and no second output."""
    assert (attempt["revision"], attempt["output_try"]) == (0, 0)
    return attempt["purpose"], attempt["turn"]


def over(scenarios: list[Scenario]) -> pytest.MarkDecorator:
    """Run a test for these scenarios."""
    return pytest.mark.parametrize(
        "result", scenarios, indirect=True, ids=[f"{point}-{more}" for point, more in scenarios]
    )


@over(ALL)
def test_every_crash_ends_with_one_decision_and_one_ledger_row(result: Result) -> None:
    assert result.view.state == "posted"
    (item,), (decision,), (row,) = result.items, result.decisions, result.ledger
    assert (item["status"], item["cause"]) == ("decided", "approval")
    assert (decision["status"], decision["kind"]) == ("done", "approve")
    assert (row["review_item_id"], row["amount_cents"]) == (item["id"], SHORT_CENTS)
    assert row["candidate_id"] == candidate_id(CASE, "refund_too_low")
    assert result.ledger_inserts == 1
    # No change of state happened twice.
    states = ["investigating", "in_review", "decision_queued", "posted"]
    assert result.audit == [f"case.{state}" for state in states]


@over(ALL)
def test_a_crash_point_kills_the_worker_once(result: Result) -> None:
    assert result.crash.exit_code != 0
    assert result.crash.status == "PENDING"
    assert result.crash.crash_point["cleared_at"] is not None
    assert result.crash.pid != result.second_pid


@over(ALL)
def test_one_trace_runs_from_start_to_posting(result: Result) -> None:
    ours = [span for span in result.spans if span.scope == "recon"]
    assert {span.trace_id for span in ours} == {result.traceparent.split("-")[1]}
    assert result.view.trace_id == result.traceparent.split("-")[1]
    assert "case.post" in {span.name for span in ours}
    # One span for each attempt, also for the one that was lost, and none counted twice.
    recorded = Counter(s.attributes["attempt_id"] for s in ours if "attempt_id" in s.attributes)
    assert recorded == Counter(attempt["id"] for attempt in result.attempts)


@over(MODEL_CRASHES)
def test_attempts_after_a_crash_around_a_model_call(
    result: Result, request: pytest.FixtureRequest
) -> None:
    point, system = request.node.callspec.params["result"]
    crashed = (system, 0)
    before = CALLS[: CALLS.index(crashed)]
    lost = point != "after_save_before_checkpoint"

    # The calls saved before the crash gain nothing; every other call is paid once.
    by_call = Counter(key(a) for a in result.attempts)
    assert by_call == Counter({call: 1 for call in CALLS} | ({crashed: 2} if lost else {}))
    assert [key(a) for a in result.crash.attempts] == [*before, crashed]

    tries = [a for a in result.attempts if key(a) == crashed]
    if lost:
        first, second = tries
        assert (first["attempt_number"], first["status"], first["cost_nusd"]) == (
            1,
            "started",
            None,
        )
        assert first["reserve_nusd"] > 0
        assert (second["attempt_number"], second["status"]) == (2, "completed")
        assert (first["process_id"], second["process_id"]) == (result.crash.pid, result.second_pid)
    else:
        assert result.crash.attempts[-1] == tries[0]
    paid = [a for a in result.attempts if a["status"] == "completed"]
    assert all(a["cost_nusd"] > 0 for a in paid)
    assert len(paid) == len(CALLS)

    # Which side of the request it died on, and that nothing was asked again without need.
    received_before_crash = [*(purpose for purpose, _ in before)]
    if point != "mid_model_call":
        received_before_crash.append(str(system))
    assert result.crash.requests == received_before_crash
    extra = 1 if point == "after_response_before_save" else 0
    assert len(result.requests) == len(CALLS) + extra


@over(MODEL_CRASHES)
def test_a_lost_call_shows_as_cost_unknown(result: Result, request: pytest.FixtureRequest) -> None:
    point, _ = request.node.callspec.params["result"]
    view = result.view
    assert view.unknown_costs == (0 if point == "after_save_before_checkpoint" else 1)
    assert [a.cost_nusd for a in view.attempts] == [a["cost_nusd"] for a in result.attempts]
    assert [a.id for a in view.attempts] == [a["id"] for a in result.attempts]
    assert view.cost_nusd == sum(a["cost_nusd"] or 0 for a in result.attempts)


@over([one for one in MODEL_CRASHES if one[0] == "after_save_before_checkpoint"])
def test_a_saved_response_is_there_before_its_checkpoint(result: Result) -> None:
    assert result.crash.attempts[-1]["status"] == "completed"
    # DBOS ran the step again: it had no checkpoint of the last one that was started.
    assert result.steps > result.crash.steps


@over(LEDGER_CRASHES)
def test_a_crash_after_the_ledger_commit(result: Result, request: pytest.FixtureRequest) -> None:
    _, system = request.node.callspec.params["result"]
    assert result.crash.ledger_rows == 1
    # The transaction has its own checkpoint, and DBOS does not know of it yet.
    assert result.crash.committed_steps - result.crash.steps
    assert result.attempts == result.crash.attempts
    assert len(result.attempts) == len(CALLS)
    unique = "uq_ledger_book_case" in result.ledger_indexes
    assert unique == (system is None)
