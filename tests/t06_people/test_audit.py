"""What T6 writes to the audit log, and that secrets go nowhere (section 6)."""

import logging

import pytest
import sqlalchemy as sa
from t06_support import (
    CHEAP,
    CLI,
    DAY,
    NOW,
    PASSWORD,
    ROLES,
    WRONG,
    actor_of,
    add_client,
    add_token,
    add_user,
    attempt,
    printed,
    rows,
    signed_in,
)

from recon.audit import AuditEntry, read_audit
from recon.clients import TokenRefused, authorize, issue_token, revoke_tokens
from recon.domain import Role
from recon.identity import change_role, create_user, disable_user, sign_out
from recon.permissions import PermissionDenied
from recon.store import read_session, write_audit, write_session


def entries(engine: sa.Engine) -> list[tuple[object, object, object, object]]:
    """Actor, action, target and detail of every audit row, oldest first."""
    found = sorted(rows(engine, "audit"), key=lambda row: str(row["id"]).zfill(9))
    return [(row["actor"], row["action"], row["target"], row["detail"]) for row in found]


def test_account_changes_name_who_made_them(engine: sa.Engine) -> None:
    admin = add_user(engine, "ann", "admin")
    by = actor_of(admin)
    with write_session(engine) as session:
        user = create_user(
            session, username="ada", password=PASSWORD, role="viewer", actor=by, params=CHEAP
        )
        change_role(session, user_id=user.id, role="approver", actor=by)
        disable_user(session, user_id=user.id, actor=by)
        disable_user(session, user_id=user.id, actor=by)
    target = actor_of(user)
    assert entries(engine) == [
        (CLI, "user.create", by, {"role": "admin"}),
        (by, "user.create", target, {"role": "viewer"}),
        (by, "user.role", target, {"from": "viewer", "to": "approver"}),
        (by, "user.disable", target, None),
    ]


def test_sign_ins_are_recorded(engine: sa.Engine) -> None:
    ada = actor_of(add_user(engine, "ada"))
    leaver = add_user(engine, "leo")
    with write_session(engine) as session:
        disable_user(session, user_id=leaver.id, actor=CLI, now_ms=NOW)
    before = len(entries(engine))
    token = signed_in(engine, "ada").token
    with write_session(engine) as session:
        sign_out(session, token=token, now_ms=NOW)
        sign_out(session, token=token, now_ms=NOW)
        sign_out(session, token="unknown", now_ms=NOW)
    attempt(engine, "nobody")
    attempt(engine, "leo")
    for _ in range(5):
        attempt(engine, "ada", WRONG)
    attempt(engine, "ada")
    system = "system:identity"
    assert entries(engine)[before:] == [
        (ada, "session.sign_in", ada, None),
        (ada, "session.sign_out", ada, None),
        (system, "session.refused", "user:unknown", {"cause": "unknown_name"}),
        (system, "session.refused", actor_of(leaver), {"cause": "disabled"}),
        *[(system, "session.refused", ada, {"cause": "wrong_password"})] * 5,
        (system, "session.refused", ada, {"cause": "locked"}),
    ]


def test_client_changes_are_recorded(engine: sa.Engine) -> None:
    owner = add_user(engine, "olivia", "operator")
    by = actor_of(add_user(engine, "ann", "admin"))
    before = len(entries(engine))
    client = add_client(engine, owner)
    with write_session(engine) as session:
        issued = issue_token(
            session,
            client_id=client.id,
            interface="a2a",
            scopes=["reports:read", "cases:read"],
            actor=by,
            now_ms=NOW,
        )
        authorize(session, token=issued.token, interface="a2a", now_ms=NOW)
        revoke_tokens(session, client_id=client.id, actor=by, now_ms=NOW)
        revoke_tokens(session, client_id=client.id, actor=by, now_ms=NOW)
    target = f"client:{client.id}"
    detail = {
        "interface": "a2a",
        "scopes": ["cases:read", "reports:read"],
        "expires_at": NOW + 30 * DAY,
    }
    assert entries(engine)[before:] == [
        (CLI, "client.create", target, {"owner": actor_of(owner)}),
        (by, "token.issue", target, detail),
        (by, "token.revoke", target, {"count": 1}),
    ]


def test_no_secret_reaches_the_audit_log_a_repr_an_error_or_a_log(
    engine: sa.Engine, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG, logger="recon")
    typed = "a password typed as a name"
    owner = add_user(engine, "olivia", "operator")
    session_result = signed_in(engine, "olivia")
    refused = [attempt(engine, "olivia", WRONG), attempt(engine, typed, WRONG)]
    client = add_client(engine, owner)
    issued = add_token(engine, client)
    errors: list[str] = []
    with read_session(engine) as session:
        grant = authorize(session, token=issued.token, interface="mcp", now_ms=NOW)
        with pytest.raises(PermissionDenied) as denied:
            authorize(
                session, token=issued.token, interface="mcp", scope="reports:read", now_ms=NOW
            )
        errors.append(printed(denied.value))
        with pytest.raises(TokenRefused) as wrong:
            authorize(session, token=issued.token, interface="a2a", now_ms=NOW)
        errors.append(printed(wrong.value))
    with write_session(engine) as session:
        with pytest.raises(PermissionDenied) as not_admin:
            create_user(
                session,
                username="eve",
                password=PASSWORD,
                role="admin",
                actor=actor_of(owner),
                params=CHEAP,
            )
        errors.append(printed(not_admin.value))
        sign_out(session, token=session_result.token, now_ms=NOW)
        revoke_tokens(session, client_id=client.id, actor=CLI, now_ms=NOW)

    stored = [str(row["password_hash"]) for row in rows(engine, "users")]
    secrets = [PASSWORD, WRONG, typed, session_result.token, issued.token, *stored]
    secrets += [part for value in stored for part in value.split("$")[4:]]
    secrets += [str(row["token_hash"]) for row in rows(engine, "sessions") + rows(engine, "tokens")]
    assert len(secrets) == 10

    audit = rows(engine, "audit")
    assert len(audit) == 8
    places = {
        "audit": repr(audit),
        "repr": repr([owner, session_result, *refused, client, issued, grant]),
        "errors": "".join(errors),
        "log": caplog.text,
    }
    leaks = [
        (place, secret) for place, text in places.items() for secret in secrets if secret in text
    ]
    assert leaks == []


@pytest.mark.parametrize("role", ROLES)
def test_only_an_admin_reads_the_log(engine: sa.Engine, role: Role) -> None:
    user = add_user(engine, "ada", role)
    with read_session(engine) as session:
        if role == "admin":
            assert len(read_audit(session, actor=actor_of(user))) == 1
        else:
            with pytest.raises(PermissionDenied) as caught:
                read_audit(session, actor=actor_of(user))
            assert caught.value.code == "role"


def test_the_log_is_read_newest_first_in_pages(engine: sa.Engine) -> None:
    with write_session(engine) as session:
        for number in range(5):
            write_audit(
                session,
                actor="system:test",
                action="test.write",
                target=f"row-{number}",
                detail={"number": number},
            )
    with read_session(engine) as session:
        everything = read_audit(session, actor=CLI)
        first = read_audit(session, actor=CLI, limit=2)
        second = read_audit(session, actor=CLI, limit=2, before_id=first[-1].id)
    assert [entry.target for entry in everything] == [f"row-{n}" for n in (4, 3, 2, 1, 0)]
    assert first == everything[:2]
    assert second == everything[2:4]
    newest = everything[0]
    assert newest == AuditEntry(
        id=newest.id,
        at=newest.at,
        actor="system:test",
        action="test.write",
        target="row-4",
        detail={"number": 4},
    )
