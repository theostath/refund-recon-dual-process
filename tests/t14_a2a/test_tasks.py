"""Every state of a task, getting, listing and cancelling (AC-33, AC-36, AC-38)."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any, get_args

import pytest
import sqlalchemy as sa
from t13_cases import candidate
from t13_support import rpc
from t14_support import INVALID, NOT_CANCELABLE, NOT_FOUND, NOWHERE, Task, World, message, read_task

from recon import store
from recon.domain import CaseState

STATES: dict[CaseState, str] = {
    "queued": "SUBMITTED",
    "investigating": "WORKING",
    "in_review": "AUTH_REQUIRED",
    "decision_queued": "WORKING",
    "posted": "COMPLETED",
    "already_posted": "COMPLETED",
    "closed_match": "COMPLETED",
    "closed_no_correction": "COMPLETED",
    "closed_rejected": "COMPLETED",
    "cancelled": "CANCELED",
}


# States


def test_every_state_of_a_case(world: World) -> None:
    """Section 7's table; each state also has a sentence of its own."""
    assert set(STATES) == set(get_args(CaseState))
    agent = world.agent()
    task = agent.start("n1")
    sentences = set()
    for state, expected in STATES.items():
        world.set_state(task.id, state)
        found = agent.get(task.id)
        assert (found.id, found.context_id) == (task.id, task.context_id)
        assert found.state == expected, state
        assert found.data is not None
        assert found.data["state"] == state
        sentences.add(found.text)
        if expected == "COMPLETED":
            assert found.result == found.data
            assert agent.get(task.id).artifacts == found.artifacts  # with the same ID
        else:
            assert found.artifacts == [], state
    assert len(sentences) == len(STATES)


def test_a_case_that_cannot_be_started(world: World) -> None:
    """Refused cases are tasks, which stay; a posted one is posted by anyone."""
    agent = world.agent()
    run_id = world.run("n1", "hidden")
    world.write(
        sa.insert(store.ledger).values(
            book_id=1,
            case_id="case-n2",
            run_id=run_id,
            review_item_id="item",
            candidate_id="c",
            proposed_candidate_id="c",
            correction_type="refund_too_low",
            amount_cents=1,
            decided_by=world.people["approver"],
            posted_at=1,
        )
    )
    # The database has the hidden case, but the console does not serve it.
    refusals = {"nowhere": "unknown", "hidden": "unknown", "n1": "open", "n2": "posted"}
    for name, why in refusals.items():
        task = agent.start(name)
        assert (task.state, task.artifacts) == ("REJECTED", [])
        assert task.data is not None
        assert (task.data["refused"], task.data["state"]) == (why, None)
        assert agent.get(task.id) == task
        assert agent.fail("CancelTask", {"id": task.id}).number == NOT_CANCELABLE
    assert len(world.rows(store.runs)) == 1


def test_what_a_waiting_and_a_finished_task_say(world: World) -> None:
    agent = world.agent()
    task = agent.start("n1")
    world.review(task.id, ("low_confidence", "high_value"))
    world.add_attempt(task.id, agent.client_id, cost_nusd=1_234, status="completed")
    world.add_attempt(task.id, agent.client_id)
    waiting = agent.get(task.id)
    expected = {
        "handle": task.id,
        "case_id": "case-n1",
        "refused": None,
        "state": "in_review",
        "candidate": candidate("n1"),
        "reasons": ["low_confidence", "high_value"],
        "check": "passed",
        "cost_nusd": 1_234,
        "unknown_costs": 1,
        "summary": waiting.text,
    }
    assert (waiting.state, waiting.data) == ("AUTH_REQUIRED", expected)
    world.set_state(task.id, "posted", final_candidate_id=candidate("n1")["id"])
    done = agent.get(task.id)
    assert done.state == "COMPLETED"
    assert done.result == expected | {"state": "posted", "summary": done.text}


# Others


def test_the_task_of_another_client(world: World) -> None:
    """AC-33: it looks exactly like one that does not exist."""
    agent, other = world.agent(), world.agent()
    task, refused = agent.start("n1"), agent.start("nowhere")
    before = world.written()
    requests: list[tuple[str, Any]] = [
        ("GetTask", lambda one: {"id": one}),
        ("CancelTask", lambda one: {"id": one}),
        ("SubscribeToTask", lambda one: {"id": one}),
        ("SendMessage", lambda one: message("n2", "key", taskId=one)),
        ("SendStreamingMessage", lambda one: message("n2", "key", taskId=one)),
    ]
    for method, params in requests:
        answers = {
            other.send(rpc(method, params(one))).content
            for one in (task.id, refused.id, NOWHERE, "no such task")
        }
        assert len(answers) == 1, method
        assert other.fail(method, params(task.id)).number == NOT_FOUND
    with_context = message("n2", taskId=task.id, contextId=task.context_id)
    assert other.fail("SendMessage", with_context).number == NOT_FOUND
    assert other.ask("ListTasks", {})["tasks"] == []
    assert world.written() == before
    # Another token of the same client is not someone else.
    assert world.token(agent.client_id).get(task.id) == task


# Lists


def listed(agent: Any, **params: object) -> list[Task]:  # noqa: ANN401
    """The tasks of one page."""
    return [read_task(one) for one in agent.ask("ListTasks", params)["tasks"]]


def test_listing_tasks(world: World) -> None:
    """Newest change first, a page at a time."""
    agent = world.agent()
    assert agent.ask("ListTasks", {}) == {
        "tasks": [],
        "nextPageToken": "",
        "pageSize": 50,
        "totalSize": 0,
    }
    tasks = [agent.start(name) for name in ("n0", "n1", "n2", "nowhere")]
    base = 1_800_000_000_000
    for number, state in ((0, "closed_match"), (2, "in_review"), (1, "queued")):
        world.set_state(tasks[number].id, state, updated_at=base + number * 1_000)  # type: ignore[arg-type]
    requests = store.client_requests
    world.write(
        sa.update(requests).where(requests.c.run_id == tasks[3].id).values(created_at=base + 1_500)
    )
    order = [tasks[number].id for number in (2, 3, 1, 0)]

    found = listed(agent)
    assert [one.id for one in found] == order
    times = [datetime.fromisoformat(one.timestamp).timestamp() * 1_000 for one in found]
    assert times == [base + 2_000, base + 1_500, base + 1_000, base]
    assert found[0] == agent.get(order[0])
    assert all(one.artifacts == [] for one in found)
    assert listed(agent, includeArtifacts=True)[-1] == agent.get(order[-1])

    first = agent.ask("ListTasks", {"pageSize": 3})
    assert (len(first["tasks"]), first["pageSize"], first["totalSize"]) == (3, 3, 4)
    second = agent.ask("ListTasks", {"pageSize": 3, "pageToken": first["nextPageToken"]})
    assert second["nextPageToken"] == ""
    assert [one["id"] for one in first["tasks"] + second["tasks"]] == order

    waiting = listed(agent, status="TASK_STATE_AUTH_REQUIRED")
    assert [one.id for one in waiting] == [tasks[2].id]
    one_context = listed(agent, contextId=tasks[1].context_id)
    assert [one.id for one in one_context] == [tasks[1].id]
    assert listed(agent, contextId="nobody's") == []
    late = datetime.fromtimestamp((base + 1_200) / 1_000).astimezone().isoformat()
    assert [one.id for one in listed(agent, statusTimestampAfter=late)] == order[:2]


def test_a_list_has_nothing_from_the_other_interface(world: World) -> None:
    """Also if the same client started it: a task of A2A came through A2A."""
    agent = world.agent()
    mine = agent.start("n1")
    world.token(agent.client_id, interface="mcp").start("n2")
    refused = world.token(agent.client_id, interface="mcp").start("nowhere")
    assert refused is not None
    assert len(world.rows(store.client_requests, client_id=agent.client_id)) == 3
    found = agent.ask("ListTasks", {})
    assert [one["id"] for one in found["tasks"]] == [mine.id]
    assert found["totalSize"] == 1


def test_a_list_with_wrong_parameters(shared: World) -> None:
    agent = shared.agent()
    for params in ({"pageSize": 0}, {"pageSize": 101}, {"pageSize": -1}, {"pageToken": "mine"}):
        assert agent.fail("ListTasks", params).number == INVALID, params


# Cancelling


@pytest.mark.parametrize("state", ["queued", "investigating", "in_review"])
def test_cancelling(world: World, state: CaseState) -> None:
    agent = world.agent()
    task = agent.start("n1")
    if state == "in_review":
        world.review(task.id)
    else:
        world.set_state(task.id, state)
    # A token may be allowed to cancel and not to read, so the answer has only the state.
    only = world.token(agent.client_id, scopes=["investigations:create"])
    found = read_task(only.ask("CancelTask", {"id": task.id}))
    assert (found.id, found.context_id, found.state) == (task.id, task.context_id, "CANCELED")
    assert (found.data, found.artifacts) == (None, [])
    assert world.state(task.id) == "cancelled"
    assert world.rows(store.audit)[-1]["actor"] == f"client:{agent.client_id}"
    assert agent.get(task.id).state == "CANCELED"
    assert agent.fail("CancelTask", {"id": task.id}).number == NOT_CANCELABLE


@pytest.mark.parametrize("state", [one for one in STATES if STATES[one] == "COMPLETED"])
def test_a_finished_task_cannot_be_cancelled(world: World, state: CaseState) -> None:
    agent = world.agent()
    task = agent.start("n1")
    world.set_state(task.id, state)
    assert agent.fail("CancelTask", {"id": task.id}).number == NOT_CANCELABLE
    assert world.state(task.id) == state


def test_cancelling_after_a_decision(world: World) -> None:
    agent = world.agent()
    task = agent.start("n1")
    world.review(task.id)
    assert world.decide("approver", task.id) == (200, None)
    assert agent.fail("CancelTask", {"id": task.id}).number == NOT_CANCELABLE
    assert world.state(task.id) == "decision_queued"


def test_cancelling_while_a_person_decides(world: World) -> None:
    """AC-38: whichever is saved first stands, and exactly one is."""
    agent = world.agent()
    with ThreadPoolExecutor(2) as pool:
        for number in range(6):
            task = agent.start(f"n{number}")
            world.review(task.id)
            cancel = pool.submit(agent.body, "CancelTask", {"id": task.id})
            decide = pool.submit(world.decide, "approver", task.id)
            cancelled, decided = "result" in cancel.result(30), decide.result(30)
            state = world.state(task.id)
            if cancelled:
                assert (decided, state) == ((409, "conflict"), "cancelled")
            else:
                assert cancel.result()["error"]["code"] == NOT_CANCELABLE
                assert (decided, state) == ((200, None), "decision_queued")
                world.set_state(task.id, "closed_rejected")  # only 3 may be active
