"""The limits of a client, at the limit and one past it (section 7, AC-33, AC-35)."""

import gc
import json
import weakref
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor

import pytest
from starlette.testclient import TestClient
from starlette.types import Receive, Scope, Send
from t13_support import Agent, World, calling, refusal, rpc

from recon import store

LIMIT = 65_536
PING = json.dumps(rpc("ping")).encode()


def pieces(content: bytes) -> Iterator[bytes]:
    """Send a body in parts, so that it is announced without a length."""
    for start in range(0, len(content), 10_000):
        yield content[start : start + 10_000]


def finish(agent: Agent, handle: str) -> None:
    """Get an investigation out of the way."""
    assert agent.call("cancel_investigation", handle=handle).code is None


# Requests a minute


def test_the_minute_slides() -> None:
    from recon.interfaces.auth import REQUESTS_PER_MINUTE, RequestLimit

    assert REQUESTS_PER_MINUTE == 30
    now = 1_000.0
    limit = RequestLimit(clock=lambda: now)
    assert limit.take("one") is None
    now += 10
    assert [limit.take("one") for _ in range(29)] == [None] * 29
    assert limit.take("one") == 50
    assert limit.take("other") is None
    now += 49.5
    assert limit.take("one") == 1  # never 0, and what was refused did not count
    now += 0.5
    assert limit.take("one") is None  # the first one is exactly a minute old
    assert limit.take("one") == 10
    now += 10
    assert [limit.take("one") for _ in range(29)] == [None] * 29
    assert limit.take("one") == 50


def test_quiet_clients_take_no_memory() -> None:
    from recon.interfaces.auth import RequestLimit

    class ClientId(str):
        """Text whose end can be noticed."""

    now = 1_000.0
    limit = RequestLimit(clock=lambda: now)
    quiet = ClientId("quiet")
    kept = weakref.ref(quiet)
    assert limit.take(quiet) is None
    del quiet
    now += 59
    assert limit.take("other") is None
    gc.collect()
    assert kept() is not None
    now += 1
    assert limit.take("other") is None
    gc.collect()
    assert kept() is None


def test_the_limit_holds_between_threads() -> None:
    from recon.interfaces.auth import RequestLimit

    limit = RequestLimit(clock=lambda: 5.0)
    with ThreadPoolExecutor(16) as pool:
        answers = list(pool.map(lambda _: limit.take("one"), range(500)))
    assert answers.count(None) == 30


def test_thirty_requests_a_minute(shared: World) -> None:
    agent, other = shared.agent(), shared.agent()
    second_token = shared.token(agent.client_id)
    for _ in range(15):
        assert agent.send().status_code == 200
        assert second_token.send().status_code == 200
    for refused in (agent.send(), second_token.send(), agent.send(method="GET")):
        assert refusal(refused) == (429, "rate")
        assert 1 <= int(refused.headers["retry-after"]) <= 60
    assert other.send().status_code == 200  # of the same person


def test_what_counts_as_a_request(shared: World) -> None:
    agent = shared.agent()
    for _ in range(40):  # nobody's
        assert Agent(shared, "", "x" * 43).send().status_code == 401
    assert agent.send(b" " * (LIMIT + 1)).status_code == 413
    assert agent.send(method="GET").status_code == 405
    assert agent.send(b"{").status_code == 400
    assert agent.harmless("get_investigation").code == "not_found"
    assert agent.send(rpc("notifications/initialized", number=None)).status_code == 202
    for _ in range(25):
        assert agent.send().status_code == 200
    assert refusal(agent.send()) == (429, "rate")
    # The size is looked at after the count, and the token before it.
    assert refusal(agent.send(b" " * (LIMIT + 1))) == (429, "rate")


def test_requests_in_parallel(shared: World) -> None:
    agent = shared.agent()
    with ThreadPoolExecutor(10) as pool:
        answers = list(pool.map(lambda _: agent.send().status_code, range(45)))
    assert sorted(answers) == [200] * 30 + [429] * 15


def test_both_interfaces_share_the_gate_and_the_count(shared: World) -> None:
    """T14 puts the same gate before its own app."""
    from recon.interfaces import auth

    seen: list[str] = []

    async def inner(scope: Scope, receive: Receive, send: Send) -> None:
        seen.append(scope[auth.TOKEN])
        body = (await receive())["body"]
        headers = [(b"content-type", b"text/plain"), (b"content-length", b"%d" % len(body))]
        await send({"type": "http.response.start", "status": 200, "headers": headers})
        await send({"type": "http.response.body", "body": body})

    mcp = shared.agent()
    a2a = shared.token(mcp.client_id, interface="a2a")
    gate = auth.ClientGate(inner, shared=shared.shared, interface="a2a")
    client = TestClient(gate, base_url=shared.origin)  # not entered: the gate has no lifespan

    def send(agent: Agent, content: bytes = b"hello") -> tuple[int, str]:
        headers = {"Authorization": f"Bearer {agent.token}"}
        answer = client.post("/", content=content, headers=headers)
        assert "content-length" not in answer.headers
        return answer.status_code, answer.text

    assert send(mcp)[0] == 401
    assert mcp.send().status_code == 200
    assert send(a2a) == (200, "hello")
    assert send(a2a, b"x" * LIMIT) == (200, "x" * LIMIT)
    assert send(a2a, b"x" * (LIMIT + 1))[0] == 413
    assert seen == [a2a.token] * 2
    for _ in range(13):
        assert send(a2a)[0] == 200
        assert mcp.send().status_code == 200
    assert send(a2a)[0] == 429
    assert mcp.send().status_code == 429


# Size


def test_the_size_of_a_request(shared: World) -> None:
    agent = shared.agent()
    largest = PING + b" " * (LIMIT - len(PING))
    for content in (largest, pieces(largest)):
        assert agent.send(content).status_code == 200
    for content in (largest + b" ", pieces(largest + b" ")):
        assert refusal(agent.send(content)) == (413, "too_large")
    nobody = Agent(shared, "", None)
    assert nobody.send(largest + b" ").status_code == 401


def test_a_request_that_is_too_large_does_nothing(world: World) -> None:
    agent = world.agent()
    message = calling("start_investigation", case_id="case-n1", request_id="r")
    content = json.dumps(message).encode()
    assert agent.send(content + b" " * LIMIT).status_code == 413
    assert world.rows(store.client_requests) == []


# Investigations


def test_three_active_and_repeats_at_the_limit(world: World) -> None:
    """AC-35: a known request is recognised first."""
    agent = world.agent()
    started = [agent.start(f"n{number}", f"key-{number}").value for number in range(3)]
    refused = agent.start("n3", "key-3").error
    assert (refused["code"], refused["limit"]) == ("limit", "active")
    assert agent.start("n1", "key-1").value == started[1]
    assert agent.start("n3", "key-1").code == "request_mismatch"
    assert len(world.rows(store.runs)) == 3
    assert len(world.rows(store.client_requests)) == 3

    # The same request ID of another client is another request.
    other = world.agent()
    assert other.start("n4", "key-1").value["handle"] != started[1]["handle"]
    finish(agent, started[0]["handle"])
    assert agent.start("n3", "key-3").value["state"] == "queued"
    # Also after the end.
    assert agent.start("n0", "key-0").value["state"] == "cancelled"


def test_active_ones_in_parallel(world: World) -> None:
    """AC-33."""
    agent = world.agent()
    with ThreadPoolExecutor(8) as pool:
        found = list(pool.map(lambda number: agent.start(f"n{number}"), range(8)))
    assert sorted(one.code or "started" for one in found) == ["limit"] * 5 + ["started"] * 3
    assert len(world.rows(store.runs)) == 3


def test_ten_waiting_for_a_person(world: World) -> None:
    agent = world.agent()
    handles = []
    for number in range(10):
        handles.append(agent.start(f"n{number}").value["handle"])
        world.review(handles[-1])
    refused = agent.start("n10", "late").error
    assert (refused["code"], refused["limit"]) == ("limit", "waiting")
    assert len(world.rows(store.client_requests)) == 10
    finish(agent, handles[0])
    assert agent.start("n10", "late").value["state"] == "queued"


@pytest.mark.parametrize(("spent", "code"), [(200_000_000, None), (200_000_001, "limit")])
def test_a_quarter_of_a_dollar_a_day(world: World, spent: int, code: str | None) -> None:
    """With $0.05 kept for the one that starts."""
    agent, other = world.agent(), world.agent()
    first = agent.start("n0", "first").value
    world.add_attempt(first["handle"], agent.client_id, cost_nusd=spent, status="completed")
    finish(agent, first["handle"])
    found = agent.start("n1")
    assert found.code == code
    if code is not None:
        assert found.error["limit"] == "daily"
        assert agent.start("n0", "first").value["state"] == "cancelled"
    assert other.start("n2").code is None


def test_the_work_of_another_client(world: World) -> None:
    """AC-33: a handle of someone else looks exactly like one that does not exist."""
    agent, other = world.agent(), world.agent()
    handle = agent.start("n1").value["handle"]
    refused = agent.start("n1").value["handle"]
    for tool in ("get_investigation", "cancel_investigation"):
        answers = [
            other.send(calling(tool, handle=asked)).content
            for asked in (handle, refused, "f" * 64, "no such handle")
        ]
        assert len(set(answers)) == 1, tool
        assert b"not_found" in answers[0]
    assert world.state(handle) == "queued"
    assert agent.call("get_investigation", handle=handle).value["state"] == "queued"
    # Another token of the same client is not someone else.
    again = world.token(agent.client_id).call("get_investigation", handle=handle)
    assert again.value["state"] == "queued"
