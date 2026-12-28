"""Signing in and out, and everything that ends a session (AC-25)."""

from collections.abc import Callable
from http.cookies import SimpleCookie

import pytest
import sqlalchemy as sa
from t12_support import ACTION, COOKIE, PASSWORD, PEOPLE, Person, World

from recon import identity, store
from recon.permissions import Action, role_allows

MINUTE = 60_000
SIGNED_OUT = (401, "signed_out")
HARMLESS = "/api/worker/kill"  # an operator gets a 409, as no worker runs


def age(world: World, column: str, milliseconds: int) -> None:
    """Move a time of every session into the past."""
    changed = store.sessions.c[column]
    world.write(sa.update(store.sessions).values({column: changed - milliseconds}))


def last_seen(world: World) -> int:
    """When the newest session was last used."""
    return int(world.rows(store.sessions)[-1]["last_seen_at"])


def test_signing_in_gives_a_cookie_and_what_the_role_may_do(world: World) -> None:
    for name, role in PEOPLE.items():
        answer = Person(world).post("/api/sign-in", {"username": name, "password": PASSWORD})
        assert answer.status == 200
        cookie = SimpleCookie(answer.response.headers["set-cookie"])[COOKIE]
        assert len(answer.response.headers.get_list("set-cookie")) == 1
        assert (cookie["httponly"], cookie["path"], cookie["domain"]) == (True, "/", "")
        assert cookie["samesite"].lower() == "strict"
        assert not cookie["secure"]
        assert len(cookie.value) >= 43
        world.forbidden.append(cookie.value)
        actions = {action for action in Action.__args__ if role_allows(action, role)}  # type: ignore[attr-defined]
        assert answer.body == {
            "user": {"id": world.people[name], "name": name},
            "role": role,
            "can": sorted(actions),
        }
        assert Person(world, cookie.value).read("/api/me") == answer.body


def test_a_refusal_never_says_why(world: World) -> None:
    with store.write_session(world.engine) as session:
        identity.disable_user(
            session, user_id=world.people["viewer"].removeprefix("user:"), actor="cli:local"
        )
    world.write(
        sa.update(store.users)
        .where(store.users.c.username == "approver")
        .values(locked_until_at=store.users.c.created_at + 15 * MINUTE)
    )
    nobody = Person(world)
    attempts = {
        "unknown_name": ("no-such-person", PASSWORD),
        "wrong_password": ("operator", "a wrong password"),
        "disabled": ("viewer", PASSWORD),
        "locked": ("approver", PASSWORD),
    }
    answers = {
        cause: nobody.post("/api/sign-in", {"username": name, "password": password})
        for cause, (name, password) in attempts.items()
    }
    first = answers["unknown_name"]
    assert first.outcome == (401, "refused")
    for cause, answer in answers.items():
        assert answer.status == first.status, cause
        assert answer.response.content == first.response.content, cause
        assert set(answer.response.headers) == set(first.response.headers), cause
        assert "set-cookie" not in answer.response.headers
    causes = [row["detail"]["cause"] for row in world.rows(store.audit, action="session.refused")]
    assert causes == list(attempts)


def test_signing_out_ends_this_session_only(world: World) -> None:
    here, there = world.sign_in("operator"), world.sign_in("operator")
    answer = here.post("/api/sign-out")
    assert (answer.status, answer.body) == (200, {})
    cookie = SimpleCookie(answer.response.headers["set-cookie"])[COOKIE]
    assert cookie.value == ""
    assert cookie["max-age"] == "0" or "1970" in cookie["expires"]
    assert here.get("/api/me").outcome == SIGNED_OUT
    assert here.post(HARMLESS).outcome == SIGNED_OUT
    assert there.get("/api/me").status == 200


def demote(world: World) -> None:
    """Give the operator another role."""
    with store.write_session(world.engine) as session:
        identity.change_role(
            session, user_id=world.people["operator"][5:], role="viewer", actor="cli:local"
        )


def disable(world: World) -> None:
    """Disable the operator."""
    with store.write_session(world.engine) as session:
        identity.disable_user(session, user_id=world.people["operator"][5:], actor="cli:local")


@pytest.mark.parametrize(
    "end",
    [
        demote,
        disable,
        lambda world: age(world, "last_seen_at", 30 * MINUTE),
        lambda world: age(world, "expires_at", 8 * 60 * MINUTE),
    ],
    ids=["role changed", "account disabled", "30 minutes idle", "8 hours"],
)
def test_what_ends_a_session(world: World, end: Callable[[World], None]) -> None:
    person = world.sign_in("operator")
    assert person.get("/api/me").status == 200
    end(world)
    world.stub.process_id = 4711
    assert person.get("/api/me").outcome == SIGNED_OUT
    assert person.get("/api/cases", **ACTION).outcome == SIGNED_OUT
    assert person.post(HARMLESS).outcome == SIGNED_OUT
    assert world.stub.asked == []


def test_almost_idle_is_not_idle(world: World) -> None:
    person = world.sign_in("operator")
    age(world, "last_seen_at", 30 * MINUTE - 20_000)
    assert person.get("/api/me").status == 200


def test_polling_does_not_keep_a_session_alive(world: World) -> None:
    person = world.sign_in("operator")
    run_id = world.in_review("one")
    case = f"/api/runs/{run_id}/cases/case-one"
    reads = ["/api/me", "/api/options", "/api/summary", "/api/runs", "/api/cases", case]
    for path in reads:
        age(world, "last_seen_at", MINUTE)
        before = last_seen(world)
        person.read(path)
        assert last_seen(world) == before, f"{path} counts as activity"
        assert person.get(path, **ACTION).status == 200
        assert last_seen(world) >= before + MINUTE, f"{path} with a click does not"
    age(world, "last_seen_at", MINUTE)
    before = last_seen(world)
    assert person.get("/api/me", **{"X-Recon-Action": "0"}).status == 200
    assert last_seen(world) == before
    assert person.post(HARMLESS).code == "no_worker"
    assert last_seen(world) >= before + MINUTE
