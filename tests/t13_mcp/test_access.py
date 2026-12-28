"""Who may use the MCP server, and what nobody can do through it (AC-28, 31, 32, 37)."""

import base64
from collections.abc import Callable
from typing import Any

import pytest
import sqlalchemy as sa
from fastapi import FastAPI
from fastapi.routing import iter_route_contexts
from starlette.testclient import TestClient
from t13_support import (
    COOKIE,
    HEADERS,
    PEOPLE,
    SCOPES,
    TOOLS,
    Agent,
    World,
    calling,
    refusal,
    rpc,
)

from recon import store
from recon.clients import TokenRefused
from recon.service import Service

CHANGES = (
    store.runs,
    store.cases,
    store.client_requests,
    store.decisions,
    store.ledger,
    store.books,
    store.crash_points,
)
HARMLESS = {"get_investigation": "not_found", "cancel_investigation": "not_found"}


def written(world: World) -> list[int]:
    """How many rows there are of everything that a tool could change."""
    return [len(world.rows(table)) for table in (*CHANGES, store.audit)]


# Scopes and roles


@pytest.mark.parametrize("person", [name for name in PEOPLE if name != "owner"])
@pytest.mark.parametrize("scope", [*SCOPES, "all"])
def test_every_tool_with_every_scope_and_role(shared: World, person: str, scope: str) -> None:
    given = SCOPES if scope == "all" else (scope,)
    agent = shared.agent(scopes=given, owner=person)
    for tool, (needed, _) in TOOLS.items():
        before = written(shared)
        found = agent.harmless(tool)
        expected: str | None
        if needed not in given:
            expected = "scope"
        elif needed == "investigations:create" and PEOPLE[person] != "operator":
            expected = "role"
        else:
            expected = HARMLESS.get(tool)
        assert found.code == expected, tool
        if found.code is not None:
            assert written(shared) == before, tool


# Tokens


def expired(world: World) -> Agent:
    """A token that is over now."""
    agent = world.agent()
    tokens = store.tokens
    now = sa.text("CAST(unixepoch('subsec') * 1000 AS INTEGER)")
    world.write(
        sa.update(tokens).where(tokens.c.client_id == agent.client_id).values(expires_at=now)
    )
    return agent


def revoked(world: World) -> Agent:
    """A token that was taken back."""
    agent = world.agent()
    world.revoke(agent.client_id)
    return agent


def of_a_disabled_client(world: World) -> Agent:
    """A token whose client is disabled."""
    agent = world.agent()
    clients = store.clients
    world.write(sa.update(clients).where(clients.c.id == agent.client_id).values(disabled_at=1))
    return agent


BAD_TOKENS: dict[str, Callable[[World], Agent]] = {
    "missing": lambda world: Agent(world, "", None),
    "empty": lambda world: Agent(world, "", ""),
    "invented": lambda world: Agent(world, "", "x" * 43),
    "expired": expired,
    "revoked": revoked,
    "A2A": lambda world: world.agent(interface="a2a"),
    "disabled client": of_a_disabled_client,
    "session": lambda world: Agent(world, "", world.sign_in("operator")),
}


def test_bad_tokens_all_get_the_same_answer(shared: World) -> None:
    answers = {}
    for name, make in BAD_TOKENS.items():
        agent = make(shared)
        before = written(shared)
        messages = [calling(tool, **arguments) for tool, (_, arguments) in TOOLS.items()]
        for message in (*messages, rpc("tools/list"), rpc("ping"), rpc("server/discover")):
            response = agent.send(message)
            assert refusal(response) == (401, "token"), name
            assert response.headers["www-authenticate"] == "Bearer"
            answers[response.content] = name
        assert agent.send(method="GET").status_code == 401
        assert written(shared) == before
    assert len(answers) == 1, answers


def test_the_token_is_only_read_from_its_header(shared: World) -> None:
    agent = shared.agent()
    token = str(agent.token)
    basic = base64.b64encode(f"user:{token}".encode()).decode()
    for header in (token, f"Basic {basic}", f"Token {token}", "Bearer", f"Bearer {token} {token}"):
        assert refusal(agent.send(headers={"Authorization": header})) == (401, "token"), header
    nothing: dict[str, str | None] = {"Authorization": None}
    for name in (COOKIE, "token", "Authorization"):
        assert agent.send(headers=nothing | {"Cookie": f"{name}={token}"}).status_code == 401
    query = shared.client.post(f"/mcp?token={token}&access_token={token}", json=rpc("ping"))
    assert query.status_code == 401
    assert agent.send(headers={"Authorization": f"bearer {token}"}).status_code == 200


def test_two_tokens_at_once_are_refused(shared: World) -> None:
    good = f"Bearer {shared.agent().token}"
    headers = [*HEADERS.items(), ("Authorization", good), ("Authorization", "Bearer x")]
    for sent in (headers, headers[:-2] + headers[:-3:-1]):
        response = shared.client.post("/mcp", json=rpc("ping"), headers=sent)
        assert refusal(response) == (401, "token")


def test_a_session_counts_for_nothing(shared: World) -> None:
    """AC-28: a cookie neither replaces a token nor adds to one."""
    for person in ("operator", "admin", "senior_approver"):
        cookie = f"{COOKIE}={shared.sign_in(person)}"
        nobody = Agent(shared, "", None)
        for origin in (None, shared.origin):
            response = nobody.send(headers={"Cookie": cookie, "Origin": origin})
            assert refusal(response) == (401, "token")
        reader = shared.agent(scopes=["cases:read"], owner="viewer")
        found = reader.ask(calling("get_report"), Cookie=cookie)
        assert found["result"]["structuredContent"]["error"]["code"] == "scope"


def test_an_mcp_token_opens_nothing_else(shared: World) -> None:
    agent = shared.agent()
    for path in ("/api/me", "/api/summary", "/api/audit"):
        assert agent.send(method="GET", path=path).status_code == 401


def test_changes_to_the_owner_count_at_once(world: World) -> None:
    """AC-31: between two requests of one client."""
    agent = world.agent()
    started = agent.start("n1").value
    world.change_role("owner", "approver")
    assert agent.start("n2").code == "role"
    assert agent.call("cancel_investigation", handle=started["handle"]).code == "role"
    assert agent.call("get_investigation", handle=started["handle"]).value["state"] == "queued"
    world.change_role("owner", "operator")
    assert agent.start("n2").value["state"] == "queued"
    world.disable("owner")
    assert refusal(agent.send(calling("list_cases"))) == (401, "token")


@pytest.mark.parametrize(
    ("tool", "method"),
    [
        ("start_investigation", "start_investigation"),
        ("get_investigation", "get_investigation"),
        ("cancel_investigation", "cancel_investigation"),
    ],
)
def test_the_token_is_checked_again_where_the_work_is_done(
    world: World, monkeypatch: pytest.MonkeyPatch, tool: str, method: str
) -> None:
    """It is taken back after the gate has let the request in."""
    agent = world.agent()
    real = getattr(Service, method)

    def late(self: Service, **arguments: object) -> object:
        world.revoke(agent.client_id)
        with pytest.raises(TokenRefused):
            real(self, **arguments)
        raise TokenRefused

    monkeypatch.setattr(Service, method, late)
    assert agent.harmless(tool).code == "token"


# Host, Origin and the address


def test_foreign_hosts_and_origins_are_refused(shared: World) -> None:
    agent = shared.agent()
    message = rpc("ping")
    headers = HEADERS | {"Authorization": f"Bearer {agent.token}"}
    for host in ("evil.example", "127.0.0.1", "127.0.0.1:8001", "evil.example:8000"):
        answer = shared.client.post("/mcp", json=message, headers=headers | {"Host": host})
        assert answer.status_code == 400, host
    for origin in ("http://evil.example", "http://127.0.0.1:8001", "null"):
        answer = shared.client.post("/mcp", json=message, headers=headers | {"Origin": origin})
        assert answer.status_code == 403, origin
    assert agent.send(message, headers={"Origin": shared.origin}).status_code == 200
    by_name: dict[str, str | None] = {"Host": "localhost:8000", "Origin": "http://localhost:8000"}
    assert agent.send(message, headers=by_name).status_code == 200


def test_what_the_console_refuses_has_no_length_either(shared: World) -> None:
    """F-21 concerns every address with a part `mcp`, and every request with the version header."""
    version = {"MCP-Protocol-Version": "2025-11-25"}
    foreign = {"Host": "evil.example"}
    elsewhere = {"Origin": "http://evil.example"}
    for path, headers, status in (
        ("/mcp", foreign, 400),
        ("/mcp", elsewhere, 403),
        ("/mcp/", {}, 404),
        ("/mcp/more", {}, 404),
        ("/MCP", {}, 404),
        ("/Mcp/", {}, 404),
        ("/api/mcp", {}, 403),
        ("/nowhere", version, 404),
        ("/nowhere", version | foreign, 400),
    ):
        answer = shared.client.post(path, json=rpc("ping"), headers=headers | {"X-Test": "1"})
        assert answer.status_code == status, path
        assert "content-length" not in answer.headers, (path, headers)
    # The pages of the console keep theirs.
    assert "content-length" in shared.client.get("/").headers


def test_the_server_checks_hosts_and_origins_itself(shared: World) -> None:
    """The contract asks for explicit ones, so they hold without the console in front."""
    from recon.interfaces import mcp

    running: list[Any] = []
    bare = FastAPI(lifespan=lambda _app: running[0])
    running.append(mcp.mount(bare, shared.shared))
    headers = HEADERS | {"Authorization": f"Bearer {shared.agent().token}"}
    with TestClient(bare, base_url=shared.origin) as client:
        assert client.post("/mcp", json=rpc("ping"), headers=headers).status_code == 200
        for changed in (
            {"Host": "evil.example:8000"},
            {"Host": "127.0.0.1:8001"},
            {"Origin": "http://evil.example"},
            {"Origin": "http://127.0.0.1:8001"},
        ):
            answer = client.post("/mcp", json=rpc("ping"), headers=headers | changed)
            assert 400 <= answer.status_code < 500, changed


def test_there_is_exactly_one_address(shared: World) -> None:
    from recon.console.app import create_app

    plain = create_app(shared.settings, supervisor=shared.shared, cases=[], interfaces=[])

    def paths(app: FastAPI) -> list[str]:
        return [str(route.path) for route in iter_route_contexts(app.routes)]

    added = paths(shared.app)
    for path in paths(plain):
        added.remove(path)
    assert added == ["/mcp"]
    agent = shared.agent()
    for path in ("/mcp/", "/mcp/x", "/MCP", "/sse", "/messages"):
        assert agent.send(path=path).status_code == 404, path


def test_the_server_is_found_by_itself() -> None:
    from recon.interfaces import load_interfaces

    names = [module.__name__ for module in load_interfaces()]
    assert "recon.interfaces.mcp" in names
    assert "recon.interfaces.auth" not in names


# What nobody can do here


def test_the_list_of_tools_is_exact(shared: World) -> None:
    """AC-32; every client sees the same list."""
    for agent in (shared.agent(), shared.agent(scopes=["cases:read"], owner="admin")):
        tools = agent.ask(rpc("tools/list"))["result"]["tools"]
        assert sorted(tool["name"] for tool in tools) == sorted(TOOLS)


@pytest.mark.parametrize("owner", ["senior_approver", "operator", "admin"])
def test_nothing_else_can_be_called(shared: World, owner: str) -> None:
    """AC-32: no decision, posting, book, crash point or worker, whoever owns the client."""
    agent = shared.agent(owner=owner)
    before = written(shared)
    for tool in (
        "decide",
        "approve",
        "queue_decision",
        "post",
        "open_book",
        "start_run",
        "arm_crash_point",
        "kill_worker",
        "restart_worker",
        "_investigation",
    ):
        found = agent.ask(calling(tool, review_item_id="x", kind="approve"))
        assert "error" in found or found["result"]["isError"] is True, tool
    for method in ("prompts/list", "resources/list", "resources/templates/list"):
        found = agent.ask(rpc(method))
        listed = [item for items in found.get("result", {}).values() for item in items]
        assert listed == [], method
    assert written(shared) == before


def test_no_argument_decides_anything(world: World) -> None:
    agent = world.agent()
    handle = agent.start("n1").value["handle"]
    world.review(handle)
    before = written(world)
    for tool, arguments in (
        ("get_investigation", {"handle": handle}),
        ("cancel_investigation", {"handle": handle}),
        ("start_investigation", {"case_id": "case-n1", "request_id": "approved"}),
    ):
        found = agent.call(tool, **arguments, decision="approve", kind="approve")
        assert found.code == "invalid", tool
    assert written(world) == before
    assert world.state(handle) == "in_review"


def test_an_owner_cannot_decide_a_case_of_their_client(world: World) -> None:
    """AC-37, also with the role that may decide anything."""
    agent = world.agent()
    handle = agent.start("n1").value["handle"]
    world.review(handle)
    assert world.decide("owner", handle) == (403, "role")
    for role in ("approver", "senior_approver"):
        world.change_role("owner", role)
        assert world.decide("owner", handle) == (403, "own_client")
    assert world.rows(store.decisions) == []
    assert world.decide("approver", handle) == (200, None)
    found = agent.call("get_investigation", handle=handle).value
    assert found["state"] == "decision_queued"
