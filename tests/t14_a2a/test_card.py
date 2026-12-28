"""The public Agent Card, and which addresses there are (section 7, AC-28)."""

import json

from a2a.client.card_resolver import parse_agent_card
from fastapi import FastAPI
from fastapi.routing import iter_route_contexts
from t13_support import check_text
from t14_support import CARD, UNSUPPORTED, World


def test_the_card_is_public(shared: World) -> None:
    """Whatever is sent along, and it is the same for everyone."""
    plain = shared.client.get(CARD)
    assert plain.status_code == 200
    assert plain.headers["content-type"].split(";")[0] == "application/json"
    check_text(plain.text, shared.forbidden)
    for headers in (
        {"Authorization": "Bearer nonsense"},
        {"Authorization": f"Bearer {shared.agent().token}"},
        {"Cookie": f"recon_session={shared.sign_in('admin')}"},
        {"Origin": shared.origin},
    ):
        found = shared.client.get(CARD, headers=headers)
        assert (found.status_code, found.content) == (200, plain.content), headers


def test_what_the_card_says(shared: World) -> None:
    card = shared.client.get(CARD).json()
    assert card["name"].strip()
    assert card["description"].strip()
    assert card["version"].strip()
    assert card["capabilities"].get("streaming") is True
    assert not card["capabilities"].get("pushNotifications", False)
    assert not card["capabilities"].get("extendedAgentCard", False)
    assert not card["capabilities"].get("extensions")
    (interface,) = card["supportedInterfaces"]
    assert interface == {
        "url": f"{shared.origin}/a2a",
        "protocolBinding": "JSONRPC",
        "protocolVersion": "1.0",
    }
    (name,) = card["securitySchemes"]
    scheme = card["securitySchemes"][name]
    assert scheme["httpAuthSecurityScheme"]["scheme"].lower() == "bearer"
    (requirement,) = card["securityRequirements"]
    assert list(requirement["schemes"]) == [name]
    assert card["defaultInputModes"] == card["defaultOutputModes"] == ["application/json"]
    (skill,) = card["skills"]
    assert all(skill[field] for field in ("id", "name", "description", "tags"))
    assert "person" in skill["description"].lower(), "it must say who decides"
    assert parse_agent_card(card).skills[0].id == skill["id"]


def test_what_the_card_does_not_say(shared: World) -> None:
    """No cases, no users, nothing about the inside, and no older protocol."""
    text = json.dumps(shared.client.get(CARD).json()).lower()
    for word in (
        *(f"case-{name}" for name in shared.names),
        *("owner", "approver", "claude", "openrouter", "langfuse", "dbos", "sqlite", "typesafe"),
        *('protocolversion": "0.3', "preferredtransport"),
    ):
        assert word not in text, word


def test_the_card_obeys_the_web_rules(shared: World) -> None:
    get = shared.client.get
    assert get(CARD, headers={"Host": "evil.example"}).status_code == 400
    assert get(CARD, headers={"Origin": "http://evil.example"}).status_code == 403
    for method in ("POST", "PUT", "DELETE"):
        assert shared.client.request(method, CARD).status_code == 405, method


def test_there_is_no_second_card(shared: World) -> None:
    assert shared.agent().fail("GetExtendedAgentCard", {}).number == UNSUPPORTED


def test_there_are_exactly_two_addresses(shared: World) -> None:
    from recon.console.app import create_app
    from recon.interfaces import a2a

    def paths(app: FastAPI) -> list[str]:
        return [str(route.path) for route in iter_route_contexts(app.routes)]

    plain = create_app(shared.settings, supervisor=shared.shared, cases=[], interfaces=[])
    ours = create_app(shared.settings, supervisor=shared.shared, cases=[], interfaces=[a2a])
    added = paths(ours)
    for path in paths(plain):
        added.remove(path)
    assert sorted(added) == [CARD, "/a2a"]
    agent = shared.agent()
    for path in ("/a2a/", "/a2a/x", "/a2a/message:send", "/A2A", "/tasks", "/v1/tasks"):
        assert agent.send(path=path).status_code == 404, path


def test_the_server_is_found_by_itself() -> None:
    from recon.interfaces import load_interfaces

    names = [module.__name__ for module in load_interfaces()]
    assert "recon.interfaces.a2a" in names
