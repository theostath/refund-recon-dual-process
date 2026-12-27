"""What each tool gives, and which cases there are."""

import json
from concurrent.futures import ThreadPoolExecutor

import pytest
import sqlalchemy as sa
from t13_cases import candidate, make_case, record_ids
from t13_support import COOKIE, TOOLS, World, calling, rpc

from recon import store
from recon.generate import load_cases, load_served

INVESTIGATION = {
    "handle",
    "case_id",
    "refused",
    "state",
    "candidate",
    "reasons",
    "check",
    "cost_nusd",
    "unknown_costs",
    "summary",
}


def statuses(world: World) -> dict[str, str]:
    """The status of every listed case, by name."""
    cases = world.agent().call("list_cases").value["cases"]
    assert all(set(case) == {"case_id", "status"} for case in cases)
    assert [case["case_id"] for case in cases] == sorted(case["case_id"] for case in cases)
    return {case["case_id"].removeprefix("case-"): case["status"] for case in cases}


# Cases


def test_the_cases_and_what_can_be_started(world: World) -> None:
    agent = world.agent()
    assert statuses(world) == dict.fromkeys(world.names, "available")
    first = agent.start("n1").value["handle"]
    second = agent.start("n2").value["handle"]
    world.run("n3")  # somebody else's work shows in the same way, and nothing more
    found = statuses(world)
    assert {name for name, status in found.items() if status == "open"} == {"n1", "n2", "n3"}
    assert agent.call("get_case", case_id="case-n3").value["status"] == "open"

    agent.call("cancel_investigation", handle=first)
    world.review(second)
    world.write(
        sa.insert(store.ledger).values(
            book_id=1,
            case_id="case-n4",
            run_id=second,
            review_item_id=world.rows(store.review_items)[0]["id"],
            candidate_id="c",
            proposed_candidate_id="c",
            correction_type="refund_too_low",
            amount_cents=1,
            decided_by=world.people["approver"],
            posted_at=1,
        )
    )
    found = statuses(world)
    assert [found[name] for name in ("n1", "n2", "n4")] == ["available", "open", "posted"]
    assert agent.call("get_case", case_id="case-n4").value["status"] == "posted"
    with store.write_session(world.engine) as session:
        store.open_book(session, actor=world.people["operator"])
    assert set(statuses(world).values()) == {"available"}


def test_one_case(shared: World) -> None:
    agent = shared.agent()
    found = agent.call("get_case", case_id="case-one").value
    assert found.pop("summary").strip()
    candidates = found.pop("candidates")
    assert candidate("one") in candidates
    assert len({one["id"] for one in candidates}) == len(candidates)
    assert found == {
        "case_id": "case-one",
        "status": "available",
        "record_ids": record_ids("one"),
        "clear_match": False,
        "amount_at_stake_cents": 4_000,
    }
    clear = agent.call("get_case", case_id="case-clear").value
    assert (clear["clear_match"], clear["amount_at_stake_cents"]) == (True, 0)


def test_only_served_cases_can_be_seen(world: World) -> None:
    """Also if the database has others, as after an evaluation in the same folder."""
    world.run("hidden", "n1")
    agent = world.agent()
    assert "hidden" not in statuses(world)
    hidden = agent.call("get_case", case_id="case-hidden").error
    assert hidden["code"] == "not_found"
    assert agent.call("get_case", case_id="case-invented").error == hidden
    refused = agent.start("hidden").value
    assert (refused["refused"], refused["state"]) == ("unknown", None)


def test_the_test_split_is_never_served(world: World) -> None:
    """With the cases that the console serves by itself."""
    from starlette.testclient import TestClient

    from recon.console.app import create_app
    from recon.interfaces import mcp

    agent = world.agent()
    app = create_app(world.settings, supervisor=world.shared, interfaces=[mcp])
    usual, world.client = world.client, TestClient(app, base_url=world.origin)
    try:
        with world.client:
            listed = {case["case_id"] for case in agent.call("list_cases").value["cases"]}
            assert listed == {case.id for case in load_served()}
            secret = {case.id for case in load_cases("test")}
            assert not listed & secret
            for case_id in sorted(secret)[:3]:
                assert agent.call("get_case", case_id=case_id).code == "not_found"
                refused = agent.call("start_investigation", case_id=case_id, request_id=case_id)
                assert refused.value["refused"] == "unknown"
    finally:
        world.client = usual


# Investigations


def test_an_investigation_from_start_to_review(world: World) -> None:
    agent = world.agent()
    started = agent.start("n1", "key-1").value
    assert set(started) == INVESTIGATION
    assert started.pop("summary").strip()
    handle = started["handle"]
    assert started == {
        "handle": handle,
        "case_id": "case-n1",
        "refused": None,
        "state": "queued",
        "candidate": None,
        "reasons": [],
        "check": None,
        "cost_nusd": 0,
        "unknown_costs": 0,
    }
    (request,) = world.rows(store.client_requests)
    assert (request["interface"], request["request_key"]) == ("mcp", "key-1")
    assert request["run_id"] == handle

    world.review(handle, ("low_confidence", "high_value"))
    world.add_attempt(handle, agent.client_id, cost_nusd=1_234, status="completed")
    world.add_attempt(handle, agent.client_id)
    found = agent.call("get_investigation", handle=handle).value
    assert "person" in found.pop("summary")
    assert found == {
        "handle": handle,
        "case_id": "case-n1",
        "refused": None,
        "state": "in_review",
        "candidate": candidate("n1"),
        "reasons": ["low_confidence", "high_value"],
        "check": None,
        "cost_nusd": 1_234,
        "unknown_costs": 1,
    }


def test_a_case_that_cannot_be_started(world: World) -> None:
    agent, other = world.agent(), world.agent()
    first = agent.start("n1").value["handle"]
    for asker in (agent, other):
        found = asker.start("n1", "again").value
        assert set(found) == INVESTIGATION
        assert (found["refused"], found["state"]) == ("open", None)
        assert found["handle"] != first
        # A repeat gets the same answer, also when the case has become free.
        assert asker.call("get_investigation", handle=found["handle"]).value == found
    agent.call("cancel_investigation", handle=first)
    assert other.start("n1", "again").value == found
    refused = other.call("cancel_investigation", handle=found["handle"]).error
    assert (refused["code"], refused["state"]) == ("conflict", "refused")
    assert len(world.rows(store.runs)) == 1


def test_cancelling(world: World) -> None:
    agent = world.agent()
    handle = agent.start("n1").value["handle"]
    only = world.token(agent.client_id, scopes=["investigations:create"])
    found = only.call("cancel_investigation", handle=handle).value
    assert found == {"handle": handle, "state": "cancelled"}
    assert world.rows(store.audit)[-1]["actor"] == f"client:{agent.client_id}"
    again = agent.call("cancel_investigation", handle=handle).error
    assert (again["code"], again["state"]) == ("conflict", "cancelled")

    decided = agent.start("n2").value["handle"]
    world.review(decided)
    assert world.decide("approver", decided) == (200, None)
    late = agent.call("cancel_investigation", handle=decided).error
    assert (late["code"], late["state"]) == ("conflict", "decision_queued")


# The report


def test_the_report_before_any_evaluation(world: World) -> None:
    agent = world.agent(scopes=["reports:read"], owner="viewer")
    empty = agent.call("get_report").value
    assert "no verdict yet" in empty.pop("summary")
    assert empty == {"cost_nusd": 0, "unknown_costs": 0, "verdict": None}

    run_id = world.run("n1")
    world.add_attempt(run_id, None, cost_nusd=61_100, status="completed")
    world.add_attempt(run_id, None, cost_nusd=42_000, status="completed")
    world.add_attempt(run_id, None)
    world.add_attempt(run_id, None, mode="replay", cost_nusd=999, status="completed")
    found = agent.call("get_report").value
    assert "no verdict yet" in found.pop("summary")
    assert found == {"cost_nusd": 103_100, "unknown_costs": 1, "verdict": None}
    cookie = {"Cookie": f"{COOKIE}={world.sign_in('viewer')}"}
    budget = world.client.get("/api/summary", headers=cookie).json()["budget"]
    assert {name: budget[name] for name in ("cost_nusd", "unknown_costs")} == {
        "cost_nusd": found["cost_nusd"],
        "unknown_costs": found["unknown_costs"],
    }


# Arguments


@pytest.mark.parametrize("tool", TOOLS)
def test_arguments_must_be_as_described(shared: World, tool: str) -> None:
    agent = shared.agent()
    good = dict(TOOLS[tool][1])
    before = [len(shared.rows(table)) for table in (store.client_requests, store.audit)]
    wrong: list[dict[str, object]] = [good | {"MY-OWN-SECRET": "x"}]
    for name in good:
        wrong.append({key: value for key, value in good.items() if key != name})
        for value in (
            "",
            "x" * 201,
            "MY-OWN-SECRET" * 16,
            7,
            None,
            True,
            ["MY-OWN-SECRET"],
            {"a": "b"},
        ):
            wrong.append(good | {name: value})
    for arguments in wrong[:28]:
        found = agent.call(tool, **arguments)
        assert found.code == "invalid", arguments
        assert "MY-OWN-SECRET" not in json.dumps(found.body)
    after = [len(shared.rows(table)) for table in (store.client_requests, store.audit)]
    assert before == after


def test_the_longest_and_the_strangest_request_ids(shared: World) -> None:
    agent = shared.agent()
    handles = set()
    for request_id in ("x" * 200, " ", "../../etc", "'; DROP TABLE runs; --", "\u0000", "\u20ac"):
        found = agent.call("start_investigation", case_id="case-nowhere", request_id=request_id)
        assert found.value["refused"] == "unknown"
        handles.add(found.value["handle"])
    assert len(handles) == 6


def test_what_is_no_request_is_refused(shared: World) -> None:
    agent = shared.agent()
    broken = b'{"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "\\ud800"}}'
    for content in (b"", b"{", b"[]", b"7", b"[" * 5_000, broken):
        response = agent.send(content)
        assert response.status_code < 500, content[:20]
        assert response.status_code >= 400 or "error" in response.text.lower(), content[:20]
    assert agent.send(rpc("notifications/initialized", number=None)).status_code == 202


def test_other_methods_and_sessions_do_not_exist(shared: World) -> None:
    """Stateless: there is no stream to open and no session to end."""
    agent = shared.agent()
    for method in ("GET", "DELETE", "PUT", "PATCH"):
        assert agent.send(method=method).status_code == 405, method
    with_session: dict[str, str | None] = {"Mcp-Session-Id": "a" * 32}
    assert agent.send(headers=with_session).status_code == 200
    params = {
        "notifications": {"toolsListChanged": True},
        "_meta": {
            "io.modelcontextprotocol/protocolVersion": "2026-07-28",
            "io.modelcontextprotocol/clientCapabilities": {},
        },
    }
    newest: dict[str, str | None] = {
        "MCP-Protocol-Version": "2026-07-28",
        "Mcp-Method": "subscriptions/listen",
    }
    response = agent.send(rpc("subscriptions/listen", params), headers=newest)
    assert response.json()["error"]["code"] == -32601, response.text


def test_a_waiting_tool_does_not_stop_the_console(world: World) -> None:
    """Someone else holds the database's write lock for as long as this takes."""
    agent = world.agent()
    with ThreadPoolExecutor(2) as pool:
        with store.write_session(world.engine):
            waiting = pool.submit(agent.start, "n1")
            with pytest.raises(TimeoutError):
                waiting.result(0.5)
            page = pool.submit(world.client.get, "/api/me")
            assert page.result(5).status_code == 401
            assert not waiting.done()
        assert waiting.result(20).value["state"] == "queued"


def test_shared_has_the_cases_that_are_served(shared: World) -> None:
    """The one change outside T13 (INTERFACE.md)."""
    assert dict(shared.shared.cases) == {f"case-{name}": make_case(name) for name in shared.names}
    assert shared.agent().ask(calling("list_cases"))["result"]["content"][0]["type"] == "text"
