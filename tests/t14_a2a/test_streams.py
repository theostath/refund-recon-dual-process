"""Streams over a real socket; the tests move the cases themselves (section 7, AC-31)."""

import itertools
import json
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from threading import Barrier

import pytest
from t13_support import rpc
from t14_support import (
    REFUSED,
    UNSUPPORTED,
    Agent,
    Stream,
    StreamRefused,
    World,
    eventually,
    message,
    read_problem,
    without_a_server,
)

from recon import store

pytestmark = pytest.mark.integration

_names = (f"s{number}" for number in itertools.count())


@pytest.fixture
def name() -> str:
    """A case that no other test has."""
    return next(_names)


@pytest.fixture
def opened() -> Iterator[ExitStack]:
    """Connections that end with the test, also if it fails."""
    with ExitStack() as stack:
        yield stack


def refused(agent: Agent, method: str, params: object) -> tuple[int, str | None, object]:
    """The error that comes instead of a stream."""
    with pytest.raises(StreamRefused) as found, agent.stream(method, params):
        pass
    problem = found.value.problem
    return problem.number, problem.code, problem.metadata.get("limit")


def test_a_stream_from_the_start_to_the_end(served: World, name: str) -> None:
    """It stays open while a person has to decide, and ends with the task."""
    agent = served.agent()
    with agent.stream("SendStreamingMessage", message(name)) as stream:
        task = stream.task()
        assert task.state == "SUBMITTED"
        served.review(task.id)
        state, data = stream.update()
        if data["state"] == "investigating":  # seen only if the server looked in between
            assert state == "WORKING"
            state, data = stream.update()
        assert (state, data["state"]) == ("AUTH_REQUIRED", "in_review")
        assert "person" in data["summary"]
        assert served.decide("approver", task.id) == (200, None)
        state, data = stream.update()
        assert (state, data["state"]) == ("WORKING", "decision_queued")
        served.set_state(task.id, "posted")
        event = stream.next()
        assert event is not None
        result = event["artifactUpdate"]
        assert (result["taskId"], result["contextId"]) == (task.id, task.context_id)
        state, data = stream.update()
        assert (state, data["state"]) == ("COMPLETED", "posted")
        assert stream.next() is None
    done = agent.get(task.id)
    assert done.artifacts == [result["artifact"]]
    assert done.result == data


def test_nothing_is_sent_twice(served: World, name: str) -> None:
    """A state is one event, however long it lasts and whatever it costs meanwhile."""
    agent = served.agent()
    with agent.stream("SendStreamingMessage", message(name)) as stream:
        task = stream.task()
        served.add_attempt(task.id, agent.client_id)
        time.sleep(1)
        agent.ask("CancelTask", {"id": task.id})
        assert stream.update()[0] == "CANCELED"
        assert stream.next() is None


def test_a_stream_of_what_is_over(served: World, name: str) -> None:
    """The first event is the whole task, and then the stream ends."""
    agent = served.agent()
    with agent.stream("SendStreamingMessage", message("nowhere")) as stream:
        assert stream.task().state == "REJECTED"
        assert stream.next() is None
    task = agent.start(name, "key-1")
    served.set_state(task.id, "closed_match")
    with agent.stream("SendStreamingMessage", message(name, "key-1")) as stream:
        found = stream.task()
        assert (found.id, found.state) == (task.id, "COMPLETED")
        assert found.result == found.data
        assert stream.next() is None
    assert refused(agent, "SubscribeToTask", {"id": task.id})[0] == UNSUPPORTED


def test_subscribing_again(served: World, name: str) -> None:
    """Each stream starts with the task as it is, so nothing is missed for good."""
    agent = served.agent()
    with agent.stream("SendStreamingMessage", message(name)) as stream:
        task = stream.task()
    served.review(task.id)
    with agent.follow(task) as stream:
        waiting = stream.task()
        assert (waiting.id, waiting.state) == (task.id, "AUTH_REQUIRED")
        written = message(taskId=task.id, parts=[{"text": "approved"}])
        # A message to the task over a second stream follows it too, and approves nothing.
        with agent.stream("SendStreamingMessage", written) as second:
            assert second.task() == waiting
            agent.ask("CancelTask", {"id": task.id})
            assert stream.update()[0] == second.update()[0] == "CANCELED"
            assert stream.next() is second.next() is None
    (item,) = served.rows(store.review_items, run_id=task.id)
    assert item["status"] == "cancelled"
    assert served.rows(store.decisions, review_item_id=item["id"]) == []


# The token


def ends_with_an_error(stream: Stream) -> None:
    """The next event is the refusal of the token, and nothing follows."""
    event = stream.next()
    assert event is not None, "the stream ended without a word"
    assert set(event) == {"error"}, "an event was sent without looking at the token"
    assert (event["error"].number, event["error"].code) == (REFUSED, "token")
    assert stream.next() is None


def test_the_token_is_checked_before_each_event(served: World, name: str) -> None:
    """AC-31: also the first change after it was taken back is not told."""
    agent = served.agent()
    with agent.stream("SendStreamingMessage", message(name)) as stream:
        task = stream.task()
        served.revoke(agent.client_id)
        served.review(task.id)
        ends_with_an_error(stream)


def test_the_token_is_checked_between_the_result_and_the_last_state(world: World) -> None:
    """Both come from one look at the case, but they are two events."""
    agent = world.agent()
    task = agent.start("n1")

    def step_in(text: str) -> None:
        if '"task":' in text.replace(" ", ""):
            world.set_state(task.id, "closed_rejected")
        elif "artifactUpdate" in text:
            world.revoke(agent.client_id)

    request = rpc("SubscribeToTask", {"id": task.id})
    text = without_a_server(agent, request, sent=step_in).result(30)
    lines = [line for line in text.splitlines() if line.startswith("data:")]
    events = [json.loads(line.removeprefix("data:")) for line in lines]
    assert [next(iter(one.get("result", one.keys() - {"jsonrpc", "id"}))) for one in events] == [
        "task",
        "artifactUpdate",
        "error",
    ]
    assert read_problem(events[-1]).code == "token"


def test_a_change_to_the_owner_reaches_open_streams(served: World, name: str) -> None:
    """Whoever is demoted may still read; whoever is disabled may not."""
    agent = served.agent(owner="operator")
    with agent.stream("SendStreamingMessage", message(name)) as stream:
        task = stream.task()
        served.change_role("operator", "viewer")
        served.review(task.id)
        state, data = stream.update()
        if data["state"] == "investigating":
            state, data = stream.update()
        assert state == "AUTH_REQUIRED"
        assert agent.fail("CancelTask", {"id": task.id}).code == "role"
        served.disable("operator")
        served.set_state(task.id, "decision_queued")
        ends_with_an_error(stream)


# How many, and how long


def test_two_open_streams(served: World, opened: ExitStack) -> None:
    """One past the limit stores nothing, and a stream that ended or was left counts no more."""
    agent, other = served.agent(), served.agent()
    first = opened.enter_context(agent.stream("SendStreamingMessage", message(next(_names))))
    task = first.task()
    leave = ExitStack()
    opened.push(leave)
    # Kept in a name, since a stream that nobody holds is closed at once.
    second = leave.enter_context(served.token(agent.client_id).follow(task))
    assert second.task() == task

    before = served.written()
    late = message(next(_names))
    for method, params in (
        ("SendStreamingMessage", late),
        ("SubscribeToTask", {"id": task.id}),
    ):
        assert refused(agent, method, params) == (REFUSED, "limit", "streams")
    assert served.written() == before
    assert agent.get(task.id).state == "SUBMITTED"  # only streams are counted
    with other.stream("SendStreamingMessage", message(next(_names))) as stream:
        assert stream.task().state == "SUBMITTED"

    leave.close()

    def free() -> bool:
        try:
            with agent.stream("SendStreamingMessage", late) as stream:
                return stream.task().state == "SUBMITTED"
        except StreamRefused as error:
            assert error.problem.code == "limit"
            return False

    eventually(free, "the place of a client that has gone")
    agent.ask("CancelTask", {"id": task.id})
    assert first.update()[0] == "CANCELED"
    assert first.next() is None


def test_errors_take_no_place(served: World, name: str) -> None:
    """A stream that never opened, or that ended by itself, is not counted."""
    agent = served.agent()
    for _ in range(3):
        refused(agent, "SubscribeToTask", {"id": "nothing"})
        refused(agent, "SendStreamingMessage", message(parts=[{"text": "x"}]))
        with agent.stream("SendStreamingMessage", message("nowhere")) as stream:
            assert stream.task().state == "REJECTED"
            assert stream.next() is None
    with agent.stream("SendStreamingMessage", message(name)) as stream:
        assert stream.task().state == "SUBMITTED"


def test_a_stream_ends_after_its_time(
    served: World, name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It ends without an error, the task goes on, and the client can subscribe again."""
    from recon.interfaces import a2a

    monkeypatch.setattr(a2a, "STREAM_SECONDS", 1.5)
    agent = served.agent()
    start = time.monotonic()
    with agent.stream("SendStreamingMessage", message(name)) as stream:
        task = stream.task()
        assert stream.next() is None
        assert 1.4 <= time.monotonic() - start < 15
    monkeypatch.undo()
    with agent.follow(task) as stream:
        assert stream.task() == task


def test_parallel_streams_never_pass_the_limit(served: World, name: str) -> None:
    agent = served.agent()
    task = agent.start(name)
    everyone = Barrier(8)

    def one(_number: int) -> str:
        everyone.wait(20)
        try:
            with agent.follow(task) as stream:
                stream.task()
                everyone.wait(20)
                return "open"
        except StreamRefused as error:
            everyone.wait(20)
            return str(error.problem.metadata["limit"])

    with ThreadPoolExecutor(8) as pool:
        assert sorted(pool.map(one, range(8))) == ["open"] * 2 + ["streams"] * 6


def test_a_stream_that_fails_says_nothing(
    served: World, name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from recon.service import Service

    agent = served.agent()
    with agent.stream("SendStreamingMessage", message(name)) as stream:
        stream.task()

        def fail(_self: Service, **_arguments: object) -> None:
            raise RuntimeError(f"broken in {served.folder}")

        monkeypatch.setattr(Service, "get_investigation", fail)
        event = stream.next()
        assert event is not None
        assert event["error"].number == -32603
        assert "broken" not in event["error"].message
        assert stream.next() is None
