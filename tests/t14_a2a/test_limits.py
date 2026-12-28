"""The limits of a client, which A2A and MCP share (section 7, AC-33, AC-35)."""

import json
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor

import pytest
from t13_support import refusal, rpc
from t14_support import REFUSED, Agent, World, message

from recon import store

LIMIT = 65_536


def pieces(content: bytes) -> Iterator[bytes]:
    """Send a body in parts, so that it is announced without a length."""
    for start in range(0, len(content), 10_000):
        yield content[start : start + 10_000]


def test_requests_a_minute_are_counted_over_both(shared: World) -> None:
    agent, other = shared.agent(), shared.agent()
    mcp = shared.token(agent.client_id, interface="mcp")
    for _ in range(15):
        assert agent.send().status_code == 200
        assert mcp.send().status_code == 200
    for refused in (agent.send(), mcp.send(), agent.send(rpc("SendMessage", message("one")))):
        assert refusal(refused) == (429, "rate")
        assert 1 <= int(refused.headers["retry-after"]) <= 60
    assert other.send().status_code == 200
    assert shared.client.get("/.well-known/agent-card.json").status_code == 200
    assert shared.rows(store.client_requests, client_id=agent.client_id) == []


def test_the_size_of_a_request(world: World) -> None:
    agent = world.agent()
    content = json.dumps(rpc("SendMessage", message("n1", "key-1"))).encode()
    largest = content + b" " * (LIMIT - len(content))
    for sent in (largest + b" ", pieces(largest + b" ")):
        assert refusal(agent.send(sent)) == (413, "too_large")
    assert world.rows(store.client_requests) == []
    for sent in (largest, pieces(largest)):
        assert "result" in agent.send(sent).json()
    assert Agent(world, "", None).send(largest + b" ").status_code == 401


def test_three_active_over_both_and_repeats_at_the_limit(world: World) -> None:
    """AC-35: a known message is recognised first."""
    agent = world.agent()
    mcp = world.token(agent.client_id, interface="mcp")
    first = agent.start("n0", "key-0")
    second = mcp.start("n1", "key-0").value  # the same key is another request there
    assert second["handle"] != first.id
    agent.start("n2", "key-2")
    before = world.written()
    for at_once in (True, False):
        refused = agent.fail("SendMessage", message("n3", "key-3", at_once=at_once))
        assert (refused.number, refused.code) == (REFUSED, "limit")
        assert refused.metadata["limit"] == "active"
    assert agent.fail("SendStreamingMessage", message("n3", "key-3")).code == "limit"
    assert mcp.start("n3").error["limit"] == "active"
    assert agent.start("n0", "key-0") == first
    assert agent.fail("SendMessage", message("n3", "key-0")).code == "request_mismatch"
    assert world.written() == before
    agent.ask("CancelTask", {"id": first.id})
    assert agent.start("n3", "key-3").state == "SUBMITTED"


def test_active_ones_in_parallel(world: World) -> None:
    """AC-33."""
    agent = world.agent()
    params = [message(f"n{number}") for number in range(8)]
    with ThreadPoolExecutor(8) as pool:
        bodies = list(pool.map(lambda one: agent.body("SendMessage", one), params))
    assert sum("result" in body for body in bodies) == 3
    assert len(world.rows(store.runs)) == len(world.rows(store.client_requests)) == 3


def test_ten_waiting_for_a_person(world: World) -> None:
    agent = world.agent()
    tasks = [agent.start("n0", "key-0")]
    world.review(tasks[0].id)
    for number in range(1, 10):
        tasks.append(agent.start(f"n{number}"))
        world.review(tasks[-1].id)
    refused = agent.fail("SendMessage", message("n10", "late"))
    assert (refused.code, refused.metadata["limit"]) == ("limit", "waiting")
    assert len(world.rows(store.client_requests)) == 10
    assert agent.start("n0", "key-0").state == "AUTH_REQUIRED"


@pytest.mark.parametrize(("spent", "allowed"), [(200_000_000, True), (200_000_001, False)])
def test_a_quarter_of_a_dollar_a_day_over_both(world: World, spent: int, allowed: bool) -> None:
    """With $0.05 kept for the one that starts."""
    agent = world.agent()
    mcp = world.token(agent.client_id, interface="mcp")
    first = mcp.start("n0").value["handle"]
    world.add_attempt(first, agent.client_id, cost_nusd=spent, status="completed")
    world.set_state(first, "cancelled")
    if allowed:
        assert agent.start("n1").state == "SUBMITTED"
    else:
        refused = agent.fail("SendMessage", message("n1"))
        assert (refused.code, refused.metadata["limit"]) == ("limit", "daily")
        assert len(world.rows(store.client_requests)) == 1
