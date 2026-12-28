"""Clients, their tokens and what a token allows (section 7, AC-31)."""

import hashlib
import pickle

import pytest
import sqlalchemy as sa
from t06_support import (
    CLI,
    DAY,
    NOW,
    ROLES,
    actor_of,
    add_client,
    add_token,
    add_user,
    dump,
    printed,
    rows,
)

from recon import store
from recon.clients import (
    Client,
    Grant,
    TokenRefused,
    authorize,
    create_client,
    issue_token,
    list_clients,
    revoke_tokens,
)
from recon.domain import Role
from recon.identity import change_role, disable_user
from recon.permissions import PermissionDenied
from recon.store import NotFound, read_session, write_session

YES, NO = True, False
LIFE = 30 * DAY

# Written by hand from the contract. Columns: viewer, operator, approver, senior approver, admin.
SCOPES: dict[str, tuple[bool, bool, bool, bool, bool]] = {
    "cases:read": (YES, YES, YES, YES, YES),
    "investigations:read": (YES, YES, YES, YES, YES),
    "investigations:create": (NO, YES, NO, NO, NO),
    "reports:read": (YES, YES, YES, YES, YES),
}
COLUMNS: tuple[Role, ...] = ("viewer", "operator", "approver", "senior_approver", "admin")
PAIRS = [
    (scope, role, allowed)
    for scope, row in SCOPES.items()
    for role, allowed in zip(COLUMNS, row, strict=True)
]
READS = {"cases:read", "investigations:read", "reports:read"}


def use(
    engine: sa.Engine,
    token: str | None,
    scope: str | None = None,
    interface: str = "mcp",
    at: int = NOW,
) -> Grant:
    """Authorize one request, in its own transaction."""
    with read_session(engine) as session:
        return authorize(session, token=token, interface=interface, scope=scope, now_ms=at)


def refusal(engine: sa.Engine, token: str, scope: str) -> str | None:
    """The code with which a scope is refused, or None if it is allowed."""
    try:
        use(engine, token, scope)
    except PermissionDenied as error:
        assert str(error).strip()
        return error.code
    return None


# Scopes and roles


@pytest.mark.parametrize(("scope", "role", "allowed"), PAIRS)
def test_every_scope_with_every_owner_role(
    engine: sa.Engine, scope: str, role: Role, allowed: bool
) -> None:
    token = add_token(engine, add_client(engine, add_user(engine, "olivia", role)), [scope]).token
    assert refusal(engine, token, scope) == (None if allowed else "role")
    assert use(engine, token).scopes == ({scope} if allowed else frozenset())


@pytest.mark.parametrize("missing", SCOPES)
def test_a_scope_the_token_lacks_is_refused(engine: sa.Engine, missing: str) -> None:
    client = add_client(engine, add_user(engine, "olivia", "operator"))
    token = add_token(engine, client, [scope for scope in SCOPES if scope != missing]).token
    found = {scope: refusal(engine, token, scope) for scope in SCOPES}
    assert found == {scope: "scope" if scope == missing else None for scope in SCOPES}


def test_an_unknown_scope_is_refused(engine: sa.Engine) -> None:
    client = add_client(engine, add_user(engine, "olivia", "operator"))
    token = add_token(engine, client, list(SCOPES)).token
    for scope in ("cases:decide", "", "CASES:READ"):
        assert refusal(engine, token, scope) == "scope"


def test_the_grant_names_client_owner_and_working_scopes(engine: sa.Engine) -> None:
    owner = add_user(engine, "olivia", "operator")
    client = add_client(engine, owner)
    token = add_token(engine, client, list(SCOPES)).token
    assert use(engine, token) == Grant(
        client_id=client.id, owner_id=owner.id, interface="mcp", scopes=frozenset(SCOPES)
    )


def test_a_demotion_counts_at_once(engine: sa.Engine) -> None:
    owner = add_user(engine, "olivia", "operator")
    token = add_token(engine, add_client(engine, owner), list(SCOPES)).token
    assert refusal(engine, token, "investigations:create") is None
    with write_session(engine) as session:
        change_role(session, user_id=owner.id, role="viewer", actor=CLI, now_ms=NOW)
        with pytest.raises(PermissionDenied) as caught:
            authorize(
                session, token=token, interface="mcp", scope="investigations:create", now_ms=NOW
            )
    assert caught.value.code == "role"
    assert use(engine, token).scopes == READS
    assert all(refusal(engine, token, scope) is None for scope in READS)
    with write_session(engine) as session:
        change_role(session, user_id=owner.id, role="operator", actor=CLI, now_ms=NOW)
    assert refusal(engine, token, "investigations:create") is None


# Tokens


def test_a_token_is_random_and_stored_as_a_hash(engine: sa.Engine) -> None:
    client = add_client(engine, add_user(engine, "olivia"))
    tokens = {add_token(engine, client).token for _ in range(20)}
    assert len(tokens) == 20
    assert all(len(token) >= 43 for token in tokens)  # 32 bytes in base64
    saved = rows(engine, "tokens")
    assert {row["token_hash"] for row in saved} == {
        hashlib.sha256(token.encode()).hexdigest() for token in tokens
    }
    assert not any(token in repr(saved) for token in tokens)


@pytest.mark.parametrize(("age", "alive"), [(LIFE - 1, True), (LIFE, False), (LIFE + 1, False)])
def test_a_token_lasts_thirty_days(engine: sa.Engine, age: int, alive: bool) -> None:
    issued = add_token(engine, add_client(engine, add_user(engine, "olivia")))
    assert issued.expires_at == NOW + LIFE
    if alive:
        assert use(engine, issued.token, "cases:read", at=NOW + age).scopes == {"cases:read"}
    else:
        with pytest.raises(TokenRefused):
            use(engine, issued.token, "cases:read", at=NOW + age)


@pytest.mark.parametrize(("interface", "other"), [("mcp", "a2a"), ("a2a", "mcp")])
def test_a_token_works_on_one_interface(engine: sa.Engine, interface: str, other: str) -> None:
    client = add_client(engine, add_user(engine, "olivia"))
    issued = add_token(engine, client, interface=interface)
    assert issued.interface == interface
    assert use(engine, issued.token, "cases:read", interface).interface == interface
    with pytest.raises(TokenRefused):
        use(engine, issued.token, "cases:read", other)


@pytest.mark.parametrize("interface", ["both", "", "mcp,a2a", "MCP", "http"])
def test_no_token_for_another_interface(engine: sa.Engine, interface: str) -> None:
    client = add_client(engine, add_user(engine, "olivia"))
    before = dump(engine)
    with pytest.raises(ValueError):
        add_token(engine, client, interface=interface)
    assert dump(engine) == before


@pytest.mark.parametrize("scopes", [[], ["cases:decide"], ["cases:read", "admin"]])
def test_no_token_with_bad_scopes(engine: sa.Engine, scopes: list[str]) -> None:
    client = add_client(engine, add_user(engine, "olivia"))
    before = dump(engine)
    with pytest.raises(ValueError):
        add_token(engine, client, scopes)
    assert dump(engine) == before


def test_revoking_counts_at_once(engine: sa.Engine) -> None:
    owner = add_user(engine, "olivia")
    client, other = add_client(engine, owner), add_client(engine, owner)
    tokens = [add_token(engine, client), add_token(engine, client)]
    a2a = add_token(engine, client, interface="a2a")
    kept = add_token(engine, other)
    with write_session(engine) as session:
        assert revoke_tokens(session, client_id=client.id, actor=CLI, now_ms=NOW) == 3
        with pytest.raises(TokenRefused):
            authorize(session, token=tokens[0].token, interface="mcp", now_ms=NOW)
    for issued in (*tokens, a2a):
        with pytest.raises(TokenRefused):
            use(engine, issued.token, interface=issued.interface)
    assert use(engine, kept.token).client_id == other.id
    # The client itself stays, and can get a new token.
    assert use(engine, add_token(engine, client).token).client_id == client.id


def test_revoking_one_interface(engine: sa.Engine) -> None:
    client = add_client(engine, add_user(engine, "olivia"))
    mcp, a2a = add_token(engine, client), add_token(engine, client, interface="a2a")
    with write_session(engine) as session:
        count = revoke_tokens(session, client_id=client.id, interface="mcp", actor=CLI, now_ms=NOW)
    assert count == 1
    with pytest.raises(TokenRefused):
        use(engine, mcp.token)
    assert use(engine, a2a.token, interface="a2a").client_id == client.id


def test_only_live_tokens_are_counted_when_revoking(engine: sa.Engine) -> None:
    client = add_client(engine, add_user(engine, "olivia"))
    add_token(engine, client)
    with write_session(engine) as session:
        expired = NOW + LIFE
        assert revoke_tokens(session, client_id=client.id, actor=CLI, now_ms=expired) == 0
        assert revoke_tokens(session, client_id=client.id, actor=CLI, now_ms=expired - 1) == 1
        assert revoke_tokens(session, client_id=client.id, actor=CLI, now_ms=expired - 1) == 0


def test_every_bad_token_is_refused_in_the_same_words(engine: sa.Engine) -> None:
    owner, leaver = add_user(engine, "olivia"), add_user(engine, "leo")
    good = add_token(engine, add_client(engine, owner)).token
    revoked_client = add_client(engine, owner, "revoked")
    revoked = add_token(engine, revoked_client).token
    stopped_client = add_client(engine, owner, "stopped")
    stopped = add_token(engine, stopped_client).token
    orphan = add_token(engine, add_client(engine, leaver)).token
    a2a = add_token(engine, add_client(engine, owner), interface="a2a").token
    token_hash = hashlib.sha256(good.encode()).hexdigest()
    with write_session(engine) as session:
        revoke_tokens(session, client_id=revoked_client.id, actor=CLI, now_ms=NOW)
        disable_user(session, user_id=leaver.id, actor=CLI, now_ms=NOW)
        session.execute(
            sa.update(store.clients)
            .where(store.clients.c.id == stopped_client.id)
            .values(disabled_at=NOW)
        )
    assert use(engine, good).owner_id == owner.id
    messages = set()
    bad = (None, "", "x" * 43, good + "x", token_hash, "\ud800", revoked, stopped, orphan, a2a)
    for token in bad:
        with pytest.raises(TokenRefused) as caught:
            use(engine, token, "cases:read")
        if token:
            assert token not in printed(caught.value)
        messages.add(str(caught.value))
    with pytest.raises(TokenRefused) as caught:
        use(engine, good, at=NOW + LIFE)
    messages.add(str(caught.value))
    (message,) = messages
    assert message.strip()
    copy = pickle.loads(pickle.dumps(caught.value))  # noqa: S301
    assert isinstance(copy, TokenRefused)
    assert str(copy) == message


# Clients


def test_a_client_belongs_to_a_person(engine: sa.Engine) -> None:
    olivia, ada = add_user(engine, "olivia"), add_user(engine, "ada")
    zed = add_client(engine, olivia, "zed")
    bot = add_client(engine, ada, "bot")
    assert zed == Client(
        id=zed.id, name="zed", owner_id=olivia.id, created_at=NOW, disabled_at=None
    )
    with read_session(engine) as session:
        assert list_clients(session) == (bot, zed)


def test_a_client_needs_an_active_owner(engine: sa.Engine) -> None:
    leaver = add_user(engine, "leo")
    with write_session(engine) as session:
        disable_user(session, user_id=leaver.id, actor=CLI, now_ms=NOW)
        with pytest.raises(ValueError):
            create_client(session, name="helper", owner_id=leaver.id, actor=CLI)
        with pytest.raises(NotFound):
            create_client(session, name="helper", owner_id="nobody", actor=CLI)
    assert rows(engine, "clients") == []


@pytest.mark.parametrize("name", ["", "two words", "Helper", "helper\n", "h" * 65])
def test_a_bad_client_name_is_refused(engine: sa.Engine, name: str) -> None:
    owner = add_user(engine, "olivia")
    with pytest.raises(ValueError):
        add_client(engine, owner, name)
    assert rows(engine, "clients") == []


def test_an_unknown_client_is_not_found(engine: sa.Engine) -> None:
    with write_session(engine) as session:
        with pytest.raises(NotFound):
            issue_token(
                session, client_id="nothing", interface="mcp", scopes=["cases:read"], actor=CLI
            )
        with pytest.raises(NotFound):
            revoke_tokens(session, client_id="nothing", actor=CLI)


@pytest.mark.parametrize("action", ["create", "issue", "revoke"])
def test_only_an_admin_manages_clients(engine: sa.Engine, action: str) -> None:
    """Not even the owner can issue a token for their own client."""
    users = {role: add_user(engine, role.replace("_", "-"), role) for role in ROLES}
    owner = users["operator"]
    client = add_client(engine, owner)
    add_token(engine, client)
    former = add_user(engine, "former", "admin")
    with write_session(engine) as session:
        change_role(session, user_id=former.id, role="operator", actor=CLI, now_ms=NOW)

    def act(actor: str) -> None:
        with write_session(engine) as session:
            if action == "create":
                create_client(session, name="new", owner_id=owner.id, actor=actor, now_ms=NOW)
            elif action == "issue":
                issue_token(
                    session,
                    client_id=client.id,
                    interface="mcp",
                    scopes=["cases:read"],
                    actor=actor,
                    now_ms=NOW,
                )
            else:
                revoke_tokens(session, client_id=client.id, actor=actor, now_ms=NOW)

    before = dump(engine)
    refused = [actor_of(user) for role, user in users.items() if role != "admin"]
    for actor in (*refused, actor_of(former), f"client:{client.id}", "system:worker", "agent:x"):
        with pytest.raises(PermissionDenied):
            act(actor)
    assert dump(engine) == before
    act(actor_of(users["admin"]))
    assert dump(engine) != before


def test_without_a_clock_the_system_clock_is_used(engine: sa.Engine) -> None:
    owner = add_user(engine, "olivia")
    with write_session(engine) as session:
        client = create_client(session, name="helper", owner_id=owner.id, actor=CLI)
        fresh = issue_token(
            session, client_id=client.id, interface="mcp", scopes=["cases:read"], actor=CLI
        )
        old = issue_token(
            session,
            client_id=client.id,
            interface="mcp",
            scopes=["cases:read"],
            actor=CLI,
            now_ms=fresh.expires_at - 2 * LIFE - DAY,
        )
        assert authorize(session, token=fresh.token, interface="mcp").client_id == client.id
        with pytest.raises(TokenRefused):
            authorize(session, token=old.token, interface="mcp")
