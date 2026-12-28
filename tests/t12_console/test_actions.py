"""What people change through the console: runs, decisions, books, crash points, the worker."""

from collections.abc import Callable
from typing import Any

import pytest
import sqlalchemy as sa
from t12_cases import candidate_id, candidate_ids
from t12_support import World

from recon import clients, store
from recon.models import SYSTEM2_MODELS
from recon.telemetry import open_store, read_spans

DEFAULT = "anthropic/claude-haiku-5.5"
SONNET = "anthropic/claude-sonnet-5.6"
INVALID = (422, "invalid")


def audited(world: World, action: str) -> list[tuple[str, str, Any]]:
    """Actor, target and detail of the audit rows of an action."""
    return [
        (row["actor"], row["target"], row["detail"])
        for row in world.rows(store.audit, action=action)
    ]


def test_starting_all_cases_or_chosen_ones(world: World) -> None:
    operator = world.sign_in("operator")
    first = operator.do("/api/runs", {"case_ids": ["case-one", "case-two"]})
    assert first == {
        "run_id": first["run_id"],
        "book_id": 1,
        "queued": ["case-one", "case-two"],
        "skipped": {},
    }
    rest = operator.do("/api/runs", {"case_ids": None, "model": SONNET, "effort": "high"})
    assert set(rest["queued"]) == {f"case-{name}" for name in world.names} - {
        "case-one",
        "case-two",
    }
    assert rest["skipped"] == {"case-one": "open", "case-two": "open"}
    nothing = operator.do("/api/runs")
    assert (nothing["queued"], len(nothing["skipped"])) == ([], len(world.names))

    runs = {run["run_id"]: run for run in operator.read("/api/runs")["runs"]}
    chosen = {
        run_id: (run["model"], run["effort"], run["mode"], run["cases"])
        for run_id, run in runs.items()
    }
    assert chosen == {
        first["run_id"]: (DEFAULT, "low", "live", 2),
        rest["run_id"]: (SONNET, "high", "live", 5),
        nothing["run_id"]: (DEFAULT, "low", "live", 0),
    }
    assert {run["started_by"]["name"] for run in runs.values()} == {"operator"}
    assert {actor for actor, _, _ in audited(world, "run.start")} == {world.people["operator"]}


@pytest.mark.parametrize(
    "body",
    [
        {"case_ids": []},
        {"case_ids": "case-one"},
        {"case_ids": [1]},
        {"model": "openai/gpt-9"},
        {"model": DEFAULT, "effort": "extreme"},
        {"cases": ["case-one"]},
    ],
)
def test_a_run_that_makes_no_sense(world: World, body: dict[str, Any]) -> None:
    operator = world.sign_in("operator")
    assert operator.post("/api/runs", body).outcome == INVALID
    assert operator.post("/api/runs", {"case_ids": ["case-one", "x"]}).code == "not_found"
    assert world.rows(store.runs) == []


def test_the_options_are_what_can_be_chosen(world: World) -> None:
    found = world.sign_in("operator").read("/api/options")
    assert found["mode"] == "live"
    assert found["default_effort"] == "low"
    assert found["case_ids"] == [f"case-{name}" for name in world.names]
    assert found["clear_case_ids"] == ["case-clear"]
    assert found["saved_case_ids"] is None, "live mode has no use for saved answers"
    assert [model["id"] for model in found["models"]] == list(SYSTEM2_MODELS)
    assert [model["id"] for model in found["models"] if model["default"]] == [DEFAULT]
    assert found["models"][3] == {
        "id": SONNET,
        "provider": "anthropic",
        "default": False,
        "efforts": ["low", "high"],
        "case_limit_nusd": 300_000_000,
        "input_nusd_per_token": 2_000,
        "output_nusd_per_token": 10_000,
    }
    both = ["system1", "system2"]
    assert found["crash_points"] == [
        {"name": "mid_model_call", "systems": both},
        {"name": "after_response_before_save", "systems": both},
        {"name": "after_save_before_checkpoint", "systems": both},
        {"name": "after_ledger_commit_before_checkpoint", "systems": []},
    ]


@pytest.mark.parametrize(
    ("mode", "saved", "expected"),
    [
        ("replay", ("two", "one", "elsewhere"), ["case-one", "case-two"]),
        ("replay", (), []),
        ("replay", None, None),
        ("live", ("one",), None),
    ],
)
def test_the_options_say_which_cases_have_saved_answers(
    worlds: Callable[..., World],
    mode: str,
    saved: tuple[str, ...] | None,
    expected: list[str] | None,
) -> None:
    world = worlds("clear", "one", "two", "three", saved=saved, MODEL_MODE=mode)
    found = world.sign_in("operator").read("/api/options")
    assert found["mode"] == mode
    assert found["saved_case_ids"] == expected
    assert found["clear_case_ids"] == ["case-clear"]


# Decisions


def test_three_ways_to_decide(world: World) -> None:
    run_id = world.in_review("one", "two", "high")
    approver, senior = world.sign_in("approver"), world.sign_in("senior")
    other = candidate_ids("high", "refund_too_low")[1]
    for answer in (
        approver.decide(run_id, "one", "approve"),
        approver.decide(run_id, "two", "reject"),
        senior.decide(run_id, "high", "replace", other),
    ):
        assert (answer.status, answer.body) == (200, {"state": "decision_queued"})
    saved = {
        (row["kind"], row["candidate_id"], row["decided_by"]) for row in world.rows(store.decisions)
    }
    assert saved == {
        ("approve", candidate_id("one", "refund_too_low"), world.people["approver"]),
        ("reject", None, world.people["approver"]),
        ("replace", other, world.people["senior"]),
    }
    review = approver.case(run_id, "one")["reviews"][0]
    assert review["status"] == "decided"
    assert review["decision"]["decided_by"] == {"id": world.people["approver"], "name": "approver"}
    assert review["decision"]["status"] == "queued"
    assert review["decision"]["finished_at"] is None


def test_who_may_not_decide_is_told_why(world: World) -> None:
    """The case itself says it before the person tries."""
    approver = world.sign_in("approver")
    owner = world.people["owner"]
    with store.write_session(world.engine) as session:
        client = clients.create_client(
            session, name="robot", owner_id=owner.removeprefix("user:"), actor=world.people["admin"]
        )
    runs = {
        "own_run": (world.in_review("one", started_by=owner), "one", owner),
        "own_client": (
            world.in_review("two", started_by=f"client:{client.id}", client_id=client.id),
            "two",
            owner,
        ),
        "needs_senior": (world.in_review("high"), "high", None),
    }
    odd = world.in_review("three", reasons=("suspected_instruction",))
    limit = world.in_review("four", cause="book_limit")
    world.write(
        sa.update(store.users).where(store.users.c.username == "owner").values(role="approver")
    )
    owner_now = world.sign_in("owner")
    for code, (run_id, name, actor) in runs.items():
        person = owner_now if actor else approver
        told = person.case(run_id, name)["may_decide"]
        refused = person.decide(run_id, name, "approve")
        assert refused.outcome == (403, code)
        assert told == {
            "allowed": False,
            "code": code,
            "message": refused.body["error"]["message"],
        }
    for run_id, name in ((odd, "three"), (limit, "four")):
        assert approver.decide(run_id, name, "reject").code == "needs_senior"
        assert approver.case(run_id, name)["may_decide"]["code"] == "needs_senior"
    assert world.sign_in("viewer").case(odd, "three")["may_decide"]["code"] == "role"
    senior = world.sign_in("senior").case(odd, "three")["may_decide"]
    assert senior == {"allowed": True, "code": None, "message": None}
    assert world.rows(store.decisions) == []
    assert world.sign_in("viewer").case(runs["own_client"][0], "two")["run"]["started_by"] == {
        "id": f"client:{client.id}",
        "name": "robot",
    }


def test_the_second_decision_is_a_conflict(world: World) -> None:
    run_id = world.in_review("one")
    approver, senior = world.sign_in("approver"), world.sign_in("senior")
    item = approver.rows(run_id)["one"]["review_item_id"]
    path = f"/api/reviews/{item}/decision"
    assert approver.post(path, {"kind": "approve"}).status == 200
    late = senior.post(path, {"kind": "reject"})
    assert late.outcome == (409, "conflict")
    assert late.body["error"]["state"] == "decision_queued"
    cancel = world.sign_in("operator").post(f"/api/runs/{run_id}/cases/case-one/cancel")
    assert cancel.outcome == (409, "conflict")
    assert [row["kind"] for row in world.rows(store.decisions)] == ["approve"]
    assert approver.case(run_id, "one")["may_decide"] is None


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"kind": "maybe"},
        {"kind": "replace"},
        {"kind": "replace", "candidate_id": "c-of-nobody"},
        {"kind": "approve", "candidate_id": "c-of-nobody"},
        {"kind": "approve", "reason": "because"},
        {"kind": "approve"},  # nothing was proposed
    ],
)
def test_a_decision_that_makes_no_sense(world: World, body: dict[str, Any]) -> None:
    run_id = world.in_review("one", proposed=None, cause="workflow_error")
    approver = world.sign_in("approver")
    row = approver.rows(run_id)["one"]
    assert row["proposed"] is None
    answer = approver.post(f"/api/reviews/{row['review_item_id']}/decision", body)
    assert answer.outcome == INVALID
    assert world.rows(store.decisions) == []


# The rest


def test_cancelling(world: World) -> None:
    run_id = world.in_review("one", reasons=("suspected_instruction",))
    operator = world.sign_in("operator")
    path = f"/api/runs/{run_id}/cases/case-one/cancel"
    assert operator.do(path) == {"state": "cancelled"}
    again = operator.post(path)
    assert again.outcome == (409, "conflict")
    assert again.body["error"]["state"] == "cancelled"
    # A cancelled case that had been flagged stays visible.
    row = world.sign_in("senior").rows(run_id)["one"]
    assert (row["state"], row["reasons"]) == ("cancelled", ["suspected_instruction"])
    assert (row["review_item_id"], row["waiting_since"], row["final"]) == (None, None, None)


def test_opening_a_book(world: World) -> None:
    operator = world.sign_in("operator")
    assert operator.do("/api/books") == {"book_id": 2}
    book = operator.read("/api/summary")["book"]
    assert (book["id"], book["entries"], book["posted_cents"]) == (2, 0, 0)
    assert book["opened_by"] == {"id": world.people["operator"], "name": "operator"}
    assert audited(world, "book.open") == [(world.people["operator"], "book:2", None)]


def test_arming_a_crash_point(world: World) -> None:
    operator = world.sign_in("operator")
    ledger = "after_ledger_commit_before_checkpoint"
    first = {"name": "mid_model_call", "case_id": "case-one", "system": "system2"}
    assert operator.do("/api/crash-points", first) == {}
    assert operator.do("/api/crash-points", {"name": ledger, "case_id": "case-two"}) == {}
    for body in (
        first | {"name": "somewhere"},
        first | {"system": None},
        first | {"system": "posting"},
        {"name": ledger, "case_id": "case-one", "system": "system1"},
        {"name": "mid_model_call"},
    ):
        assert operator.post("/api/crash-points", body).outcome == INVALID, body
    armed = operator.read("/api/summary")["crash_points"]
    assert [(one["name"], one["case_id"], one["system"]) for one in armed] == [
        ("mid_model_call", "case-one", "system2"),
        (ledger, "case-two", "posting"),
    ]
    assert armed[0]["armed_by"] == {"id": world.people["operator"], "name": "operator"}
    assert armed[0]["armed_at"] == world.rows(store.crash_points)[0]["armed_at"]
    world.write(
        sa.update(store.crash_points).where(store.crash_points.c.id == 1).values(cleared_at=1)
    )
    assert [one["name"] for one in operator.read("/api/summary")["crash_points"]] == [ledger]


def test_the_worker_is_ended_and_started_by_name(world: World) -> None:
    from recon.supervisor import WorkerFailed

    operator = world.sign_in("operator")
    assert operator.read("/api/summary")["worker"] == {"process_id": None}
    assert operator.do("/api/worker/restart") == {"process_id": 4711, "started": True}
    assert operator.read("/api/summary")["worker"] == {"process_id": 4711}
    assert operator.do("/api/worker/restart") == {"process_id": 4711, "started": False}
    assert operator.do("/api/worker/kill") == {"process_id": 4711}
    assert operator.post("/api/worker/kill").outcome == (409, "no_worker")
    world.stub.error = WorkerFailed("the worker ended at once, with exit code 3")
    failed = operator.post("/api/worker/restart")
    assert failed.outcome == (503, "worker_failed")
    assert "exit code 3" in failed.body["error"]["message"]
    # Only what really happened, each with the person.
    person = world.people["operator"]
    assert audited(world, "worker.restart") == [(person, "worker:4711", None)]
    assert audited(world, "worker.kill") == [(person, "worker:4711", None)]


def test_starting_a_worker_holds_no_lock(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """A real worker writes to the application database before it can be said to have started."""

    def start() -> Any:  # noqa: ANN401
        with store.write_session(world.engine) as session:
            store.write_audit(session, actor="system:worker", action="test.start", target="x")
        return type(world.stub).start(world.stub)

    monkeypatch.setattr(store, "BUSY_TIMEOUT_MS", 200)
    world.engine.dispose()  # so that this side gives up soon
    monkeypatch.setattr(world.stub, "start", start)
    assert world.sign_in("operator").do("/api/worker/restart")["started"] is True
    assert len(audited(world, "test.start")) == 1


def test_a_start_and_a_decision_are_in_the_trace_of_the_case(world: World) -> None:
    operator, approver = world.sign_in("operator"), world.sign_in("approver")
    run_id = operator.do("/api/runs", {"case_ids": ["case-one"]})["run_id"]
    trace_id = operator.case(run_id, "one")["trace_id"]
    assert trace_id is not None
    decided = world.in_review("two")
    world.write(
        sa.update(store.cases)
        .where(store.cases.c.run_id == decided)
        .values(traceparent=f"00-{trace_id}-{'b' * 16}-01")
    )
    assert approver.decide(decided, "two", "approve").status == 200
    engine = open_store(world.settings.telemetry_db_path)
    try:
        spans = [*read_spans(engine, run_id=run_id), *read_spans(engine, run_id=decided)]
    finally:
        engine.dispose()
    assert [(span.name, span.trace_id) for span in spans] == [
        ("case.start", trace_id),
        ("case.decide", trace_id),
    ]
