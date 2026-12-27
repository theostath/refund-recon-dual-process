"""The official MCP client over a real socket, with a real worker (AC-30, F-21)."""

import asyncio
import uuid
from collections.abc import AsyncIterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager

import httpx2
import pytest
from mcp import Client, MCPError
from mcp.client.streamable_http import streamable_http_client
from t13_cases import candidate
from t13_fake import RELEASE
from t13_support import REQUEST_SECONDS, TOOLS, Agent, Result, World, check_text

from recon import store

pytestmark = pytest.mark.integration

TEST_SECONDS = 60  # a client that hangs fails here
MODES = ["auto", "legacy"]  # the newest protocol, and the handshake of older clients


@asynccontextmanager
async def connected(agent: Agent, mode: str = "auto") -> AsyncIterator[Client]:
    """The official client, connected with the token of an agent."""
    headers = {"Authorization": f"Bearer {agent.token}"}
    async with (
        httpx2.AsyncClient(headers=headers, timeout=REQUEST_SECONDS, trust_env=False) as http,
        Client(
            streamable_http_client(f"{agent.world.origin}/mcp", http_client=http),
            mode=mode,
            read_timeout_seconds=REQUEST_SECONDS,
        ) as client,
    ):
        yield client


async def call(world: World, client: Client, tool: str, **arguments: str) -> Result:
    """Call a tool, and look at the whole answer."""
    found = await client.call_tool(tool, arguments)
    check_text(found.model_dump_json(), world.forbidden)
    return Result(found.structured_content, found.is_error)


async def follow(world: World, client: Client, handle: str, states: set[str]) -> Result:
    """Ask again until the investigation is in one of these states."""
    while True:
        found = await call(world, client, "get_investigation", handle=handle)
        if found.value["state"] in states:
            return found
        await asyncio.sleep(1)  # 30 requests a minute


@pytest.mark.parametrize("mode", MODES)
async def test_the_client_sees_exactly_the_six_tools(live: World, mode: str) -> None:
    async with asyncio.timeout(TEST_SECONDS), connected(live.agent(), mode) as client:
        tools = (await client.list_tools()).tools
    assert sorted(tool.name for tool in tools) == sorted(TOOLS)
    for tool in tools:
        assert tool.description
        arguments = set(TOOLS[tool.name][1])
        assert set(tool.input_schema.get("properties", {})) == arguments, tool.name
        assert set(tool.input_schema.get("required", [])) == arguments, tool.name


@pytest.mark.parametrize(("mode", "name"), [("auto", "asked"), ("legacy", "asked-too")])
async def test_the_client_completes_an_investigation(live: World, mode: str, name: str) -> None:
    """AC-30, from the list of cases to the correction that a person approved."""
    case_id = f"case-{name}"
    async with asyncio.timeout(TEST_SECONDS), connected(live.agent(), mode) as client:
        listed = (await call(live, client, "list_cases")).value["cases"]
        assert {"case_id": case_id, "status": "available"} in listed
        known = (await call(live, client, "get_case", case_id=case_id)).value
        assert candidate(name) in known["candidates"]

        started = await call(
            live, client, "start_investigation", case_id=case_id, request_id="first"
        )
        handle = started.value["handle"]
        found = (await follow(live, client, handle, {"in_review"})).value
        assert found["candidate"] == candidate(name)
        assert found["check"] == "passed"
        assert found["cost_nusd"] > 0
        assert found["unknown_costs"] == 0
        assert "low_confidence" in found["reasons"]
        assert "person" in found["summary"]
        saved = live.rows(store.cases, run_id=handle)[0]
        assert saved["proposal"]["explanation"], "System 2 was not asked"

        decided = await asyncio.to_thread(live.decide, "approver", handle)
        assert decided == (200, None)
        found = (await follow(live, client, handle, {"posted"})).value
        assert found["candidate"] == candidate(name)
    assert len(live.rows(store.ledger, run_id=handle)) == 1


async def test_starting_does_not_wait_and_cancelling_works(live: World) -> None:
    async with asyncio.timeout(TEST_SECONDS), connected(live.agent()) as client:
        started = await call(
            live, client, "start_investigation", case_id="case-held", request_id="r"
        )
        handle = started.value["handle"]
        assert started.value["state"] in ("queued", "investigating")
        await asyncio.to_thread(live.wait, handle, "investigating")
        ended = await call(live, client, "cancel_investigation", handle=handle)
        assert ended.value == {"handle": handle, "state": "cancelled"}
        (live.folder / RELEASE).touch()
        found = await call(live, client, "get_investigation", handle=handle)
        assert found.value["state"] == "cancelled"


async def test_a_clear_match_needs_nobody(live: World) -> None:
    async with asyncio.timeout(TEST_SECONDS), connected(live.agent()) as client:
        started = await call(
            live, client, "start_investigation", case_id="case-clear", request_id="r"
        )
        found = await follow(live, client, started.value["handle"], {"closed_match"})
    assert (found.value["cost_nusd"], found.value["unknown_costs"]) == (0, 0)


@pytest.mark.parametrize("mode", MODES)
async def test_the_client_can_read_our_errors(live: World, mode: str) -> None:
    agent = live.agent()
    async with asyncio.timeout(TEST_SECONDS):
        async with connected(agent, mode) as client:
            unknown = await call(live, client, "get_investigation", handle="f" * 64)
            assert unknown.code == "not_found"
            live.revoke(agent.client_id)
            with pytest.raises(MCPError) as refused:
                await client.call_tool("list_cases", {})
            assert refused.value.error.data == {"code": "token"}


@pytest.mark.parametrize("mode", MODES)
async def test_the_client_can_read_the_limit(live: World, mode: str) -> None:
    async with asyncio.timeout(TEST_SECONDS), connected(live.agent(), mode) as client:
        with pytest.raises(MCPError) as refused:
            for _ in range(31):
                await client.call_tool("get_report", {})
    assert refused.value.error.data == {"code": "rate"}


def test_many_answers_on_one_connection(live: World) -> None:
    """F-21: each kind of answer ends where it should, so that the next one is read right."""
    agent = live.agent()
    too_large = b" " * 65_537
    for _ in range(3):
        assert agent.harmless("get_report").code is None
        assert agent.send(method="GET").status_code == 405
        assert agent.send(too_large).status_code == 413
        assert agent.send(headers={"Authorization": None}).status_code == 401
        assert agent.send(b"{").status_code == 400
        assert agent.send(headers={"Host": "evil.example"}).status_code == 400
        assert agent.send(headers={"Origin": "http://evil.example"}).status_code == 403
        assert agent.send(path="/mcp/").status_code == 404
        assert agent.harmless("list_cases").code is None


def test_limits_hold_in_parallel_over_the_socket(live: World) -> None:
    """AC-33, and AC-35 for the same request sent several times at once."""
    agent = live.agent()
    request_id = uuid.uuid4().hex
    with ThreadPoolExecutor(8) as pool:
        same = list(pool.map(lambda _: agent.start("sure", request_id).value, range(8)))
        assert len({found["handle"] for found in same}) == 1
        assert len(live.rows(store.client_requests, client_id=agent.client_id)) == 1
        assert len(live.rows(store.runs, client_id=agent.client_id)) == 1
        answers = list(pool.map(lambda _: agent.send().status_code, range(40)))
    assert sorted(answers) == [200] * 22 + [429] * 18
