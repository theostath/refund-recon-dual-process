"""The official A2A client over a real socket, with a real worker that is killed (AC-34)."""

import asyncio
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from typing import Any

import httpx2
import pytest
from a2a.client import Client, ClientConfig, ClientFactory
from a2a.types import a2a_pb2
from a2a.utils.errors import (
    InvalidRequestError,
    TaskNotCancelableError,
    TaskNotFoundError,
    UnsupportedOperationError,
)
from google.protobuf.json_format import ParseDict
from t13_cases import candidate
from t13_fake import RELEASE
from t13_support import REQUEST_SECONDS, check_text
from t14_support import NOWHERE, Agent, Task, World, as_dict, message, read_task

from recon import store

pytestmark = pytest.mark.integration

TEST_SECONDS = 90  # a client that hangs fails here


@asynccontextmanager
async def connected(agent: Agent, **options: Any) -> AsyncIterator[Client]:  # noqa: ANN401
    """The official client, which knows only the address of the console and its token."""
    headers = {"Authorization": f"Bearer {agent.token}"}
    async with httpx2.AsyncClient(
        headers=headers, timeout=REQUEST_SECONDS, trust_env=False
    ) as http:
        factory = ClientFactory(ClientConfig(httpx_client=http, **options))
        async with await factory.create_from_url(agent.world.origin) as client:
            yield client


def request(name: str, key: str) -> a2a_pb2.SendMessageRequest:
    """A message about a case."""
    return ParseDict(message(name, key, at_once=False), a2a_pb2.SendMessageRequest())


def read(world: World, found: Any) -> Task:  # noqa: ANN401 - a task of the protocol
    """A task that the client got, after a look at all of it."""
    text = as_dict(found)
    check_text(str(text), world.forbidden)
    return read_task(text)


async def send(world: World, client: Client, name: str, key: str) -> Task:
    """Send a message without a stream."""
    (event,) = [event async for event in client.send_message(request(name, key))]
    return read(world, event.task)


async def test_the_client_goes_on_through_a_kill(live: World) -> None:
    """AC-34: one stream from the message to the posted correction, and one ledger row."""
    agent = live.agent()
    seen: list[dict[str, Any]] = []

    async def reached(state: str) -> None:
        while not any(state in str(event) for event in seen):
            assert not following.done(), "the stream has ended"
            await asyncio.sleep(0.05)

    async def follow() -> None:
        async for event in client.send_message(request("held", "key-1")):
            seen.append(as_dict(event))

    async with asyncio.timeout(TEST_SECONDS), connected(agent) as client:
        following = asyncio.create_task(follow())
        try:
            await reached("TASK_STATE_WORKING")
            task_id = str(live.rows(store.client_requests, client_id=agent.client_id)[0]["run_id"])

            def asked() -> list[dict[str, Any]]:
                return live.rows(store.attempts, run_id=task_id, purpose="system2")

            while not asked():
                await asyncio.sleep(0.05)
            first = await asyncio.to_thread(live.supervisor.kill)
            found = read(live, await client.get_task(a2a_pb2.GetTaskRequest(id=task_id)))
            assert found.state == "WORKING"
            await asyncio.to_thread(live.start_worker)
            assert live.supervisor.running() != first
            (live.folder / RELEASE).touch()

            await reached("TASK_STATE_AUTH_REQUIRED")
            assert not following.done()
            assert live.rows(store.ledger, run_id=task_id) == []
            decided = await asyncio.to_thread(live.decide, "approver", task_id)
            assert decided == (200, None)
            await following
        finally:
            following.cancel()

        again = await client.get_task(a2a_pb2.GetTaskRequest(id=task_id))
        done = read(live, again)
        # The same message once more, as after a lost connection.
        (event,) = [event async for event in client.send_message(request("held", "key-1"))]
        assert read(live, event.task) == done

    check_text(str(seen), live.forbidden)
    assert "task" in seen[0]
    assert seen[-1]["statusUpdate"]["status"]["state"] == "TASK_STATE_COMPLETED"
    assert done.state == "COMPLETED"
    assert done.result["state"] == "posted"
    assert done.result["candidate"] == candidate("held")
    assert done.result["check"] == "passed"
    assert done.result["unknown_costs"] == 1  # the call that was lost
    assert done.result["cost_nusd"] > 0
    assert len(live.rows(store.ledger, case_id="case-held")) == 1
    assert len(live.rows(store.runs, client_id=agent.client_id)) == 1
    assert [one["status"] for one in asked()][-1] == "completed"
    (saved,) = live.rows(store.cases, run_id=task_id)
    assert "PERSON_1" in saved["proposal"]["explanation"], "the test proves nothing"
    # So the detector ran, and the models saw a placeholder and not the name.
    assert list(live.rows(store.reductions, run_id=task_id)[0]["names"]) == ["PERSON_1"]


async def test_the_client_without_streams(live: World) -> None:
    """A blocking send comes back when a person is needed, or when all is over."""
    async with (
        asyncio.timeout(TEST_SECONDS),
        connected(live.agent(), streaming=False) as client,
    ):
        waiting = await send(live, client, "asked", "key-1")
        assert waiting.state == "AUTH_REQUIRED"
        assert waiting.data is not None
        assert waiting.data["candidate"] == candidate("asked")
        clear = await send(live, client, "clear", "key-2")
        assert (clear.state, clear.result["state"]) == ("COMPLETED", "closed_match")
        assert (clear.result["cost_nusd"], clear.result["unknown_costs"]) == (0, 0)
        found = await client.list_tasks(a2a_pb2.ListTasksRequest())
        assert {task.id for task in found.tasks} == {waiting.id, clear.id}


async def test_the_client_that_polls(live: World) -> None:
    async with (
        asyncio.timeout(TEST_SECONDS),
        connected(live.agent(), streaming=False, polling=True) as client,
    ):
        started = await send(live, client, "asked-too", "key-1")
        assert started.state in ("SUBMITTED", "WORKING")
        ended = read(live, await client.cancel_task(a2a_pb2.CancelTaskRequest(id=started.id)))
        assert ended.state == "CANCELED"


async def test_the_client_can_read_our_errors(live: World) -> None:
    agent = live.agent()
    async with asyncio.timeout(TEST_SECONDS), connected(agent, streaming=True) as client:
        with pytest.raises(TaskNotFoundError):
            await client.get_task(a2a_pb2.GetTaskRequest(id=NOWHERE))
        (event,) = [event async for event in client.send_message(request("nowhere", "key-1"))]
        refused = read(live, event.task)
        with pytest.raises(TaskNotCancelableError):
            await client.cancel_task(a2a_pb2.CancelTaskRequest(id=refused.id))
        with pytest.raises(UnsupportedOperationError):
            async for _ in client.subscribe(a2a_pb2.SubscribeToTaskRequest(id=refused.id)):
                pass
        reader = live.token(agent.client_id, scopes=["investigations:read"])
        async with connected(reader, streaming=False) as limited:
            with pytest.raises(InvalidRequestError) as found:
                await send(live, limited, "clear", "key-2")
            assert found.value.data == {"code": "scope"}
            live.revoke(agent.client_id)
            with pytest.raises(InvalidRequestError, match="token"):
                await limited.get_task(a2a_pb2.GetTaskRequest(id=refused.id))


def test_many_answers_on_one_connection(live: World) -> None:
    """F-21: each kind of answer ends where it should, so that the next one is read right."""

    def parts() -> Iterator[bytes]:
        yield b" " * 65_537

    agent = live.agent()
    for _ in range(3):
        assert agent.ask("ListTasks", {})["tasks"] == []
        assert agent.send(method="GET").status_code == 405
        assert agent.send(parts()).status_code == 413
        assert agent.send(headers={"Authorization": None}).status_code == 401
        assert agent.send(headers={"Origin": "http://evil.example"}).status_code == 403
        assert agent.fail("GetTask", {"id": NOWHERE}).number == -32001
