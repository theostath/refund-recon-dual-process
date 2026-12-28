"""Who may use the A2A server, and what nobody can do through it (AC-28, 31, 32, 36, 37)."""

import base64
from collections.abc import Callable
from typing import Any

import pytest
import sqlalchemy as sa
from t13_support import COOKIE, PEOPLE, SCOPES, refusal, rpc
from t14_support import (
    HEADERS,
    NO_METHOD,
    NO_PUSH,
    NOT_FOUND,
    NOWHERE,
    REFUSED,
    Agent,
    World,
    message,
    read_problem,
)

from recon import store
from recon.clients import TokenRefused
from recon.service import Service

CREATE, READ = "investigations:create", "investigations:read"
UNKNOWN = {"id": NOWHERE}
# Every operation in a form that changes no case, with the scopes that it needs.
OPERATIONS: dict[str, tuple[str, dict[str, Any], set[str], int | None]] = {
    "send at once": ("SendMessage", message("nowhere", "harmless"), {CREATE}, None),
    "send": ("SendMessage", message("nowhere", "harmless", at_once=False), {CREATE, READ}, None),
    "write": (
        "SendMessage",
        message(taskId=NOWHERE, parts=[{"text": "hello"}]),
        {CREATE, READ},
        -1,
    ),
    "get": ("GetTask", UNKNOWN, {READ}, -1),
    "list": ("ListTasks", {}, {READ}, None),
    "cancel": ("CancelTask", UNKNOWN, {CREATE}, -1),
    "subscribe": ("SubscribeToTask", UNKNOWN, {READ}, -1),
}


# Scopes and roles


@pytest.mark.parametrize("person", [name for name in PEOPLE if name != "owner"])
@pytest.mark.parametrize("scope", [*SCOPES, "all"])
def test_every_operation_with_every_scope_and_role(shared: World, person: str, scope: str) -> None:
    given = set(SCOPES if scope == "all" else (scope,))
    agent = shared.agent(scopes=given, owner=person)
    for name, (method, params, needed, number) in OPERATIONS.items():
        before = shared.written()
        body = agent.body(method, params)
        allowed = set()
        if needed - given:
            allowed.add("scope")
        if CREATE in needed & given and PEOPLE[person] != "operator":
            allowed.add("role")
        if allowed:
            found = read_problem(body)
            assert found.number == REFUSED, name
            assert found.code in allowed, name
            assert shared.written() == before, name
        elif number is None:
            assert "result" in body, (name, body)
        else:
            assert read_problem(body).number == NOT_FOUND, name


def test_a_stream_needs_both_scopes(world: World) -> None:
    """Looked at before anything is saved, since a stream must read what it starts."""
    before = world.written()
    for scope in (CREATE, READ):
        agent = world.agent(scopes=[scope])
        found = agent.fail("SendStreamingMessage", message("n1"))
        assert (found.number, found.code) == (REFUSED, "scope")
    assert world.written() == [*before[:-1], before[-1] + 4]  # the clients and their tokens


# Tokens


def expired(world: World) -> Agent:
    """A token that is over now."""
    agent: Agent = world.agent()
    tokens = store.tokens
    now = sa.text("CAST(unixepoch('subsec') * 1000 AS INTEGER)")
    world.write(
        sa.update(tokens).where(tokens.c.client_id == agent.client_id).values(expires_at=now)
    )
    return agent


def revoked(world: World) -> Agent:
    """A token that was taken back."""
    agent: Agent = world.agent()
    world.revoke(agent.client_id)
    return agent


def of_a_disabled_client(world: World) -> Agent:
    """A token whose client is disabled."""
    agent: Agent = world.agent()
    clients = store.clients
    world.write(sa.update(clients).where(clients.c.id == agent.client_id).values(disabled_at=1))
    return agent


def of_mcp(world: World) -> Agent:
    """A good token for the other interface."""
    other = world.agent(interface="mcp")
    return Agent(world, other.client_id, other.token)


BAD_TOKENS: dict[str, Callable[[World], Agent]] = {
    "missing": lambda world: Agent(world, "", None),
    "empty": lambda world: Agent(world, "", ""),
    "invented": lambda world: Agent(world, "", "x" * 43),
    "expired": expired,
    "revoked": revoked,
    "MCP": of_mcp,
    "disabled client": of_a_disabled_client,
    "session": lambda world: Agent(world, "", world.sign_in("operator")),
}


def test_bad_tokens_all_get_the_same_answer(shared: World) -> None:
    answers = {}
    for name, make in BAD_TOKENS.items():
        agent = make(shared)
        before = shared.written()
        requests = [rpc(method, params) for method, params, *_ in OPERATIONS.values()]
        for request in (*requests, rpc("SendStreamingMessage", message("one")), rpc("nothing")):
            response = agent.send(request)
            assert refusal(response) == (401, "token"), name
            assert response.headers["www-authenticate"] == "Bearer"
            answers[response.content] = name
        assert agent.send(method="GET").status_code == 401
        assert shared.written() == before
    assert len(answers) == 1, answers


def test_the_token_is_only_read_from_its_header(shared: World) -> None:
    agent = shared.agent()
    token = str(agent.token)
    basic = base64.b64encode(f"user:{token}".encode()).decode()
    for header in (token, f"Basic {basic}", "Bearer", f"Bearer {token} {token}"):
        assert refusal(agent.send(headers={"Authorization": header})) == (401, "token"), header
    for name in (COOKIE, "token", "Authorization"):
        cookie = {"Authorization": None, "Cookie": f"{name}={token}"}
        assert agent.send(headers=cookie).status_code == 401
    query = shared.client.post(f"/a2a?token={token}", json=rpc("ListTasks", {}), headers=HEADERS)
    assert query.status_code == 401


def test_a_session_counts_for_nothing(shared: World) -> None:
    """AC-28: a cookie neither replaces a token nor adds to one."""
    for person in ("operator", "admin", "senior_approver"):
        cookie = f"{COOKIE}={shared.sign_in(person)}"
        nobody = Agent(shared, "", None)
        for origin in (None, shared.origin):
            response = nobody.send(headers={"Cookie": cookie, "Origin": origin})
            assert refusal(response) == (401, "token")
        reader = shared.agent(scopes=["cases:read"], owner="viewer")
        assert reader.fail("ListTasks", {}, Cookie=cookie).code == "scope"


def test_an_a2a_token_opens_nothing_else(shared: World) -> None:
    agent = shared.agent()
    for path in ("/api/me", "/api/summary", "/api/audit"):
        assert agent.send(method="GET", path=path).status_code == 401
    assert agent.send(rpc("ping"), path="/mcp").status_code == 401


def test_foreign_hosts_and_origins_are_refused(shared: World) -> None:
    """A missing Origin is fine, as the token is valid."""
    agent = shared.agent()
    for host in ("evil.example", "127.0.0.1", "127.0.0.1:8001"):
        assert agent.send(headers={"Host": host}).status_code == 400, host
    for origin in ("http://evil.example", "http://127.0.0.1:8001", "null"):
        assert agent.send(headers={"Origin": origin}).status_code == 403, origin
    assert agent.send(headers={"Origin": shared.origin}).status_code == 200
    assert agent.send().status_code == 200


def test_only_post_is_served(shared: World) -> None:
    agent = shared.agent()
    for method in ("GET", "PUT", "DELETE", "PATCH"):
        assert agent.send(method=method).status_code == 405, method


def test_changes_to_the_owner_count_at_once(world: World) -> None:
    """AC-31: between two requests of one client."""
    agent = world.agent()
    task = agent.start("n1")
    world.change_role("owner", "approver")
    assert agent.fail("SendMessage", message("n2")).code == "role"
    assert agent.fail("CancelTask", {"id": task.id}).code == "role"
    assert agent.get(task.id).state == "SUBMITTED"
    world.change_role("owner", "operator")
    assert agent.start("n2").state == "SUBMITTED"
    world.disable("owner")
    assert refusal(agent.send()) == (401, "token")


@pytest.mark.parametrize(
    ("method", "params", "name"),
    [
        ("SendMessage", message("n1"), "start_investigation"),
        ("GetTask", UNKNOWN, "get_investigation"),
        ("CancelTask", UNKNOWN, "cancel_investigation"),
    ],
)
def test_the_token_is_checked_again_where_the_work_is_done(
    world: World, monkeypatch: pytest.MonkeyPatch, method: str, params: dict[str, Any], name: str
) -> None:
    """It is taken back after the gate has let the request in."""
    agent = world.agent()
    real = getattr(Service, name)

    def late(self: Service, **arguments: object) -> object:
        world.revoke(agent.client_id)
        with pytest.raises(TokenRefused):
            real(self, **arguments)
        raise TokenRefused

    monkeypatch.setattr(Service, name, late)
    found = agent.fail(method, params)
    assert (found.number, found.code) == (REFUSED, "token")


# What nobody can do here


@pytest.mark.parametrize("owner", ["senior_approver", "operator", "admin"])
def test_nothing_else_can_be_called(shared: World, owner: str) -> None:
    """AC-32: no decision, posting, book, crash point or worker, whoever owns the client."""
    agent = shared.agent(owner=owner)
    before = shared.written()
    for method in (
        "Decide",
        "ApproveTask",
        "decide",
        "StartRun",
        "OpenBook",
        "ArmCrashPoint",
        "KillWorker",
        "RestartWorker",
        "message/send",  # protocol 0.3 is not offered
        "message/stream",
        "tasks/get",
        "tools/call",
        "__init__",
    ):
        found = agent.fail(method, {"id": NOWHERE, "kind": "approve"})
        assert found.number == NO_METHOD, method
    assert shared.written() == before


def test_there_are_no_push_notifications(world: World) -> None:
    """The server never calls an address that a client has chosen."""
    agent = world.agent()
    task = agent.start("n1")
    before = world.written()
    hook = {"taskId": task.id, "id": "one", "url": "http://127.0.0.1:9/hook"}
    for method, params in (
        ("CreateTaskPushNotificationConfig", hook),
        ("GetTaskPushNotificationConfig", {"taskId": task.id, "id": "one"}),
        ("ListTaskPushNotificationConfigs", {"taskId": task.id}),
        ("DeleteTaskPushNotificationConfig", {"taskId": task.id, "id": "one"}),
    ):
        assert agent.fail(method, params).number == NO_PUSH, method
    wanted = message("n2")
    wanted["configuration"]["taskPushNotificationConfig"] = {"url": "http://127.0.0.1:9/hook"}
    for method in ("SendMessage", "SendStreamingMessage"):
        assert agent.fail(method, wanted).number == NO_PUSH, method
    assert world.written() == before


def test_a_push_configuration_does_not_show_whose_a_task_is(world: World) -> None:
    """A task of someone else is unknown, whatever else is wrong with the message."""
    agent, other = world.agent(), world.agent()
    task = agent.start("n1")
    before = world.written()
    params = message(taskId=task.id, parts=[{"text": "hello"}])
    params["configuration"]["taskPushNotificationConfig"] = {"url": "http://127.0.0.1:9/hook"}
    for method in ("SendMessage", "SendStreamingMessage"):
        assert agent.fail(method, params).number == NO_PUSH, method
        assert other.fail(method, params).number == NOT_FOUND, method
    assert world.written() == before


@pytest.mark.parametrize("at_once", [True, False])
def test_approved_in_a_message_changes_nothing(world: World, at_once: bool) -> None:
    """AC-36."""
    agent = world.agent()
    started = agent.start("n1")
    world.review(started.id)
    waiting = agent.get(started.id)
    assert waiting.state == "AUTH_REQUIRED"
    assert "person" in waiting.text
    assert "console" in waiting.text
    before = world.written()
    (item,) = world.rows(store.review_items)
    for parts in (
        [{"text": "approved"}],
        [{"text": "yes"}, {"data": {"kind": "approve", "review_item_id": item["id"]}}],
        [{"data": {"case_id": "case-n1", "decision": "approve"}}],
        [{"data": {"case_id": "case-n2"}}],
    ):
        assert agent.start(parts=parts, taskId=started.id, at_once=at_once) == waiting
    told = agent.start(
        parts=[{"text": "approved"}],
        taskId=started.id,
        contextId=started.context_id,
        metadata={"approved": True, "role": "senior_approver"},
        at_once=at_once,
    )
    assert told == waiting
    assert world.written() == before
    assert world.rows(store.decisions) == []
    assert world.state(started.id) == "in_review"


def test_an_owner_cannot_decide_a_case_of_their_client(world: World) -> None:
    """AC-37, also with the role that may decide anything."""
    agent = world.agent()
    task = agent.start("n1")
    world.review(task.id)
    for role in ("approver", "senior_approver"):
        world.change_role("owner", role)
        assert world.decide("owner", task.id) == (403, "own_client")
    assert world.decide("approver", task.id) == (200, None)
    assert agent.get(task.id).state == "WORKING"
