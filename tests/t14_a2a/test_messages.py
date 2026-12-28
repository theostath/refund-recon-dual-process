"""Sending a message: its format, both modes, repeats, and what it may not be (AC-35)."""

import json
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from typing import Any

import pytest
from t13_support import rpc, wait_until
from t14_support import (
    INVALID,
    NOT_FOUND,
    REFUSED,
    UNSUPPORTED,
    WRONG_VERSION,
    World,
    message,
    read_problem,
    read_task,
    without_a_server,
)

from recon import store
from recon.domain import CaseState, outside_run_id

SECRET = "MY-OWN-SECRET"
DATA = {"data": {"case_id": "case-n1"}}


# Starting


def test_a_send_that_need_not_wait_does_not(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """First in this file, since a server that waits here makes most of the others very slow."""
    from recon.interfaces import a2a

    monkeypatch.setattr(a2a, "SEND_SECONDS", 20)
    agent = world.agent()
    start = time.monotonic()
    assert agent.start("n1", at_once=True).state == "SUBMITTED"
    assert agent.start("nowhere", at_once=False).state == "REJECTED"
    task = agent.start("n2")
    # A message to an unfinished task returns it unchanged, whatever the mode.
    assert agent.start(parts=[{"text": "well?"}], taskId=task.id, at_once=False) == task
    assert time.monotonic() - start < 15


def test_a_message_starts_a_case(world: World) -> None:
    agent = world.agent()
    task = agent.start("n1", "key-1")
    assert task.state == "SUBMITTED"
    assert task.artifacts == []
    assert task.data == {
        "handle": task.id,
        "case_id": "case-n1",
        "refused": None,
        "state": "queued",
        "candidate": None,
        "reasons": [],
        "check": None,
        "cost_nusd": 0,
        "unknown_costs": 0,
        "summary": task.text,
    }
    (request,) = world.rows(store.client_requests)
    assert (request["interface"], request["request_key"]) == ("a2a", "key-1")
    assert task.id == request["run_id"] == outside_run_id("a2a", agent.client_id, "key-1")
    (run,) = world.rows(store.runs)
    assert (run["id"], run["kind"], run["client_id"]) == (task.id, "outside", agent.client_id)
    assert world.rows(store.audit)[-1]["actor"] == f"client:{agent.client_id}"


def test_the_server_assigns_the_context(world: World) -> None:
    """The protocol: who cannot take a client's context must refuse it, and not replace it."""
    agent = world.agent()
    before = world.written()
    refused = agent.fail("SendMessage", message("n1", contextId="mine"))
    assert (refused.number, refused.code) == (INVALID, "invalid")
    assert world.written() == before
    first, second = agent.start("n1"), agent.start("n2")
    assert first.context_id != second.context_id
    assert agent.get(first.id).context_id == first.context_id


def test_what_else_a_message_has_is_ignored(world: World) -> None:
    """None of it is saved or sent back."""
    agent = world.agent()
    params = message(
        "n1", metadata={"note": SECRET}, extensions=[SECRET], referenceTaskIds=[SECRET]
    )
    params |= {"metadata": {"note": SECRET}, "tenant": SECRET}
    params["message"]["parts"][0] |= {"metadata": {"a": SECRET}, "filename": SECRET}
    params["configuration"]["historyLength"] = 10
    response = agent.send(rpc("SendMessage", params))
    assert response.json()["result"]["task"]["status"]["state"] == "TASK_STATE_SUBMITTED"
    assert SECRET not in response.text
    for table in (store.runs, store.cases, store.client_requests, store.audit):
        assert SECRET not in repr(world.rows(table)), table.name


# Repeats


def test_a_repeat_gives_the_same_task(world: World) -> None:
    agent = world.agent()
    first = agent.start("n1", "key-1")
    before = world.written()
    assert agent.start("n1", "key-1") == first
    other = agent.fail("SendMessage", message("n2", "key-1"))
    assert (other.number, other.code) == (INVALID, "request_mismatch")
    assert agent.fail("SendStreamingMessage", message("n2", "key-1")).code == "request_mismatch"
    assert world.written() == before
    # Also when it has moved on, and after its end; only a message *to* it is refused then.
    world.review(first.id)
    assert agent.start("n1", "key-1", at_once=False).state == "AUTH_REQUIRED"
    world.set_state(first.id, "closed_rejected")
    assert agent.start("n1", "key-1", at_once=False).state == "COMPLETED"
    assert len(world.rows(store.runs)) == 1
    # The same ID of another client is another message.
    assert world.agent().start("n3", "key-1").id != first.id


def test_a_repeat_of_a_refused_case(world: World) -> None:
    """Also when the case has become free."""
    agent, other = world.agent(), world.agent()
    task = agent.start("n1")
    refused = other.start("n1", "key-1")
    assert refused.state == "REJECTED"
    agent.ask("CancelTask", {"id": task.id})
    assert other.start("n1", "key-1") == refused
    assert len(world.rows(store.runs)) == 1


def test_repeats_in_parallel(world: World) -> None:
    agent = world.agent()
    params = [message("n1" if number % 2 else "n2", "key-1") for number in range(12)]
    with ThreadPoolExecutor(12) as pool:
        bodies = list(pool.map(lambda one: agent.body("SendMessage", one), params))
    tasks = {one["result"]["task"]["id"] for one in bodies if "result" in one}
    errors = [one["error"]["code"] for one in bodies if "error" in one]
    assert len(tasks) == 1
    assert errors == [INVALID] * 6  # the case that came second
    assert len(world.rows(store.runs)) == len(world.rows(store.client_requests)) == 1


# Both modes


def test_the_times_are_those_of_the_contract() -> None:
    from recon.interfaces import a2a

    assert (a2a.SEND_SECONDS, a2a.STREAM_SECONDS, a2a.MAX_STREAMS) == (120, 1_800, 2)


@pytest.mark.parametrize("ending", ["in_review", "closed_match", "cancelled"])
def test_a_send_waits_until_nothing_more_happens(world: World, ending: CaseState) -> None:
    """For a final state, or one in which a person must act; not for any other change."""
    agent = world.agent()
    with ThreadPoolExecutor(1) as pool:
        waiting = pool.submit(agent.start, "n1", "key-1", at_once=False)
        wait_until(lambda: world.rows(store.cases), "the case")
        (case,) = world.rows(store.cases)
        with pytest.raises(TimeoutError):
            waiting.result(0.7)
        if ending == "in_review":
            world.review(case["run_id"])
        else:
            world.set_state(case["run_id"], "investigating")
            with pytest.raises(TimeoutError):
                waiting.result(0.7)
            world.set_state(case["run_id"], ending)
        found = waiting.result(20)
    states = {"in_review": "AUTH_REQUIRED", "closed_match": "COMPLETED", "cancelled": "CANCELED"}
    assert (found.id, found.state) == (case["run_id"], states[ending])


def test_a_send_gives_the_task_as_it_is_when_the_time_is_over(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from recon.interfaces import a2a

    monkeypatch.setattr(a2a, "SEND_SECONDS", 1.5)
    agent = world.agent()
    start = time.monotonic()
    task = agent.start("n1", at_once=False)
    assert task.state == "SUBMITTED"
    assert 1.4 <= time.monotonic() - start < 15
    world.set_state(task.id, "investigating")
    assert agent.get(task.id).state == "WORKING"


def test_a_token_that_ends_while_a_send_waits(world: World) -> None:
    agent = world.agent()
    with ThreadPoolExecutor(1) as pool:
        waiting = pool.submit(agent.fail, "SendMessage", message("n1", at_once=False))
        wait_until(lambda: world.rows(store.cases), "the case")
        world.revoke(agent.client_id)
        found = waiting.result(20)
    assert (found.number, found.code) == (REFUSED, "token")


def test_waiting_sends_hold_up_nobody(world: World) -> None:
    """All 30 requests that a client has in a minute, as repeats of one that waits."""
    agent, other = world.agent(), world.agent()
    task = agent.start("n1", "key-1")
    with ThreadPoolExecutor(30) as pool:
        waiting = [pool.submit(agent.start, "n1", "key-1", at_once=False) for _ in range(29)]
        try:
            time.sleep(1)
            start = time.monotonic()
            assert other.start("n2").state == "SUBMITTED"
            assert world.client.get("/api/me").status_code == 401
            assert time.monotonic() - start < 10
            assert not any(one.done() for one in waiting)
        finally:
            world.set_state(task.id, "closed_match")
        assert {one.result(20).state for one in waiting} == {"COMPLETED"}


def test_waiting_sends_take_no_threads_while_nothing_happens(world: World) -> None:
    """If each kept a thread between two looks, every other request would have to queue."""
    agent, other = world.agent(), world.agent()
    task, seen = agent.start("n1", "key-1"), other.start("n2")
    with ThreadPoolExecutor(29) as pool:
        waiting = [pool.submit(agent.start, "n1", "key-1", at_once=False) for _ in range(29)]
        try:
            time.sleep(1)
            start = time.monotonic()
            for _ in range(12):
                assert other.get(seen.id) == seen
            assert time.monotonic() - start < 5
            assert not any(one.done() for one in waiting)
        finally:
            world.set_state(task.id, "closed_match")
        assert {one.result(20).state for one in waiting} == {"COMPLETED"}


def test_a_send_ends_when_its_client_has_gone(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The case goes on, but nobody looks at it for a client that left."""
    from recon.interfaces import a2a

    monkeypatch.setattr(a2a, "SEND_SECONDS", 40)
    agent, gone = world.agent(), Event()
    request = rpc("SendMessage", message("n1", "key-1", at_once=False))
    waiting = without_a_server(agent, request, gone=gone)
    wait_until(lambda: world.rows(store.cases), "the case")
    (case,) = world.rows(store.cases)
    try:
        with pytest.raises(TimeoutError):
            waiting.result(1)
        gone.set()
        waiting.result(15)
        assert world.state(case["run_id"]) == "queued"
    finally:
        world.set_state(case["run_id"], "cancelled")  # so that a server that goes on ends too


# Messages to a task


def test_a_message_to_a_finished_task(world: World) -> None:
    agent = world.agent()
    cancelled, refused = agent.start("n1"), agent.start("nowhere")
    agent.ask("CancelTask", {"id": cancelled.id})
    before = world.written()
    for task in (cancelled, refused):
        for method in ("SendMessage", "SendStreamingMessage"):
            params = message("n2", taskId=task.id)
            assert agent.fail(method, params).number == UNSUPPORTED, method
    assert world.written() == before


def test_a_message_to_a_task_with_another_context(world: World) -> None:
    agent = world.agent()
    first, second = agent.start("n1"), agent.start("n2")
    params = message("n1", taskId=first.id, contextId=second.context_id)
    found = agent.fail("SendMessage", params)
    assert (found.number, found.code) == (INVALID, "invalid")


# What is no request


WRONG_PARTS: list[Any] = [
    [],
    [{"text": "case-n1"}],
    [{"text": json.dumps({"case_id": "case-n1"}), "mediaType": "application/json"}],
    [{"url": "http://127.0.0.1:9/case.json"}],
    [{"raw": "eyJjYXNlX2lkIjogImNhc2UtbjEifQ=="}],
    [DATA, DATA],
    [DATA, {"text": SECRET}],
    [{"data": {}}],
    [{"data": None}],
    [{"data": "case-n1"}],
    [{"data": ["case-n1"]}],
    [{"data": [{"case_id": "case-n1"}]}],
    [{"data": {"case_id": "case-n1", "note": SECRET}}],
    [{"data": {"caseId": "case-n1"}}],
    *([{"data": {"case_id": one}}] for one in ("", 7, None, True, ["case-n1"], {"a": SECRET})),
    [{"data": {"case_id": "x" * 201}}],
]


@pytest.mark.parametrize("method", ["SendMessage", "SendStreamingMessage"])
def test_the_format_of_a_message(world: World, method: str) -> None:
    """An error that stores nothing, and does not repeat what was sent."""
    agent = world.agent()
    before = world.written()
    for parts in WRONG_PARTS:
        response = agent.send(rpc(method, message(parts=parts)))
        assert response.json()["error"]["code"] == INVALID, parts
        assert SECRET not in response.text
    for changed in ({"messageId": ""}, {"messageId": "x" * 201}, {"role": "ROLE_AGENT"}):
        params = message("n1")
        params["message"] |= changed
        assert agent.fail(method, params).number == INVALID, changed
    assert world.written() == before


def test_a_request_without_a_message(shared: World) -> None:
    agent = shared.agent()
    before = shared.written()
    for params in ({}, {"message": {}}, {"message": None}, {"message": SECRET}, [], 7):
        assert agent.fail("SendMessage", params).number in (INVALID, REFUSED), params
    for method in ("GetTask", "CancelTask", "SubscribeToTask"):
        assert agent.fail(method, {}).number in (INVALID, NOT_FOUND), method
    assert shared.written() == before


def test_the_longest_and_the_strangest_ids(shared: World) -> None:
    agent = shared.agent()
    tasks = set()
    for key in ("x" * 200, " ", "../../etc", "'; DROP TABLE runs; --", "\u0000", "\u20ac"):
        task = agent.start("nowhere", key)
        assert task.state == "REJECTED"
        tasks.add(task.id)
    assert len(tasks) == 6
    for task_id in ("x" * 10_000, "\u0000", "../a2a", "' OR 1=1 --", "%"):
        for method in ("GetTask", "CancelTask", "SubscribeToTask"):
            assert agent.fail(method, {"id": task_id}).number == NOT_FOUND, task_id[:20]


def test_what_is_no_request_is_refused(shared: World) -> None:
    agent = shared.agent()
    before = shared.written()
    one = json.dumps(rpc("SendMessage", message("one"))).encode()
    for content in (
        *(b"", b"{", b"7", b"null", b"[]", b"\xff\xfe", b"[" * 60_000, b"[" + one + b"]"),
        one.replace(b'"2.0"', b'"1.0"'),
        one.replace(b'"case-one"', b"NaN"),
        one.replace(b'"case-one"', b"1e999"),
        one.replace(b'"case-one"', b'"\\ud800"'),
        one.replace(b'"SendMessage"', b'"\\ud800"'),
        one.replace(b'"SendMessage"', b'{"a": 1}'),
    ):
        response = agent.send(content)
        assert response.status_code < 500, content[:60]
        assert "result" not in response.json(), content[:60]
    assert shared.written() == before


# Every operation, with parameters that would work.
METHODS = (
    "SendMessage",
    "SendStreamingMessage",
    "GetTask",
    "ListTasks",
    "CancelTask",
    "SubscribeToTask",
    "CreateTaskPushNotificationConfig",
    "GetTaskPushNotificationConfig",
    "ListTaskPushNotificationConfigs",
    "DeleteTaskPushNotificationConfig",
    "GetExtendedAgentCard",
)


def parameters(method: str, task_id: str) -> dict[str, Any]:
    """What an operation needs, about a task that exists or a case that is free."""
    if method in ("SendMessage", "SendStreamingMessage"):
        return message("n2")
    return {} if method in ("ListTasks", "GetExtendedAgentCard") else {"id": task_id}


@pytest.mark.parametrize("method", METHODS)
def test_an_id_that_cannot_be_sent_back(world: World, method: str) -> None:
    """Half a character is no text, so nothing may be done that could not be answered."""
    agent = world.agent()
    task = agent.start("n1")
    before = world.written()
    for number in ("\ud800", "a\udfffb", "\ude00\ud83d"):
        response = agent.send(rpc(method, parameters(method, task.id)) | {"id": number})
        assert response.status_code == 200
        assert response.headers["content-type"].split(";")[0] == "application/json"
        body = response.json()
        assert body["id"] is None
        assert read_problem(body).number == REFUSED
        assert world.written() == before
        assert world.state(task.id) == "queued"


@pytest.mark.parametrize("escaped", [True, False])
def test_an_id_in_any_language_comes_back(world: World, escaped: bool) -> None:
    agent, number = world.agent(), "\u00e9\U0001f600"

    def send(method: str, params: object) -> Any:  # noqa: ANN401 - a response
        request = rpc(method, params) | {"id": number}
        return agent.send(json.dumps(request, ensure_ascii=escaped).encode())

    body = send("SendMessage", message("n1")).json()
    assert body["id"] == number
    task = read_task(body["result"]["task"])
    assert send("GetTask", {"id": task.id}).json()["id"] == number
    failed = send("GetTask", {"id": "nothing"}).json()
    assert (failed["id"], read_problem(failed).number) == (number, NOT_FOUND)
    stream = send("SendStreamingMessage", message("nowhere"))  # refused, so it ends at once
    (event,) = [line for line in stream.text.splitlines() if line.startswith("data:")]
    found = json.loads(event.removeprefix("data:"))
    assert found["id"] == number
    assert read_task(found["result"]["task"]).state == "REJECTED"


def test_only_protocol_1_0(shared: World) -> None:
    """The protocol reads a missing version as 0.3."""
    agent = shared.agent()
    before = shared.written()
    for version in (None, "0.3", "2.0", "nonsense"):
        headers = {"A2A-Version": version}
        assert agent.fail("SendMessage", message("one"), **headers).number == WRONG_VERSION
        found = agent.fail("SendStreamingMessage", message("one"), **headers)
        assert found.number == WRONG_VERSION
    assert shared.written() == before
