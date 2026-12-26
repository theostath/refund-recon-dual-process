"""Console sessions: tokens, time limits and what ends them (section 6, AC-25)."""

import hashlib

import pytest
import sqlalchemy as sa
from t06_support import CLI, HOUR, MINUTE, NOW, add_user, rows, signed_in

from recon.identity import User, change_role, check_session, disable_user, sign_out
from recon.store import read_session, write_session

IDLE = 30 * MINUTE
TOTAL = 8 * HOUR


def check(engine: sa.Engine, token: str, at: int = NOW) -> User | None:
    """Check a session as a request does, in its own transaction."""
    with write_session(engine) as session:
        return check_session(session, token=token, now_ms=at)


def peek(engine: sa.Engine, token: str, at: int = NOW) -> User | None:
    """Check a session without counting it as activity."""
    with read_session(engine) as session:
        return check_session(session, token=token, touch=False, now_ms=at)


def test_a_session_gives_its_user(engine: sa.Engine) -> None:
    ada, ben = add_user(engine, "ada", "approver"), add_user(engine, "ben", "operator")
    for_ada, for_ben = signed_in(engine, "ada"), signed_in(engine, "ben")
    assert check(engine, for_ada.token) == ada
    assert check(engine, for_ben.token) == ben
    assert for_ada.expires_at == NOW + TOTAL


def test_only_the_hash_of_a_random_token_is_stored(engine: sa.Engine) -> None:
    add_user(engine, "ada")
    tokens = {signed_in(engine, "ada").token for _ in range(20)}
    assert len(tokens) == 20
    assert all(len(token) >= 43 for token in tokens)  # 32 bytes in base64
    saved = rows(engine, "sessions")
    assert {row["token_hash"] for row in saved} == {
        hashlib.sha256(token.encode()).hexdigest() for token in tokens
    }
    assert not any(token in repr(saved) for token in tokens)


def test_an_unknown_token_gives_nobody(engine: sa.Engine) -> None:
    add_user(engine, "ada")
    token = signed_in(engine, "ada").token
    (saved,) = rows(engine, "sessions")
    for wrong in ("", token[:-1], token + "x", str(saved["token_hash"]), "\ud800"):
        assert check(engine, wrong) is None
    assert check(engine, token) is not None


@pytest.mark.parametrize(("idle", "alive"), [(IDLE - 1, True), (IDLE, False), (IDLE + 1, False)])
def test_thirty_minutes_idle(engine: sa.Engine, idle: int, alive: bool) -> None:
    add_user(engine, "ada")
    token = signed_in(engine, "ada").token
    assert (check(engine, token, NOW + idle) is not None) is alive
    # A refused check is not activity, so the second one is refused too.
    assert (check(engine, token, NOW + idle) is not None) is alive


@pytest.mark.parametrize(("idle", "alive"), [(IDLE - 1, True), (IDLE, False)])
def test_each_check_restarts_the_idle_time(engine: sa.Engine, idle: int, alive: bool) -> None:
    add_user(engine, "ada")
    token = signed_in(engine, "ada").token
    last_seen = NOW + 20 * MINUTE
    assert check(engine, token, last_seen) is not None
    assert (check(engine, token, last_seen + idle) is not None) is alive


def test_a_peek_is_not_activity(engine: sa.Engine) -> None:
    add_user(engine, "ada")
    token = signed_in(engine, "ada").token
    assert peek(engine, token, NOW + IDLE - 1) is not None
    assert peek(engine, token, NOW + IDLE) is None


@pytest.mark.parametrize(("age", "alive"), [(TOTAL - 1, True), (TOTAL, False), (TOTAL + 1, False)])
def test_eight_hours_in_total(engine: sa.Engine, age: int, alive: bool) -> None:
    """However busy the session is."""
    add_user(engine, "ada")
    token = signed_in(engine, "ada").token
    for step in range(1, 24):
        assert check(engine, token, NOW + step * 20 * MINUTE) is not None
    assert (check(engine, token, NOW + age) is not None) is alive


def test_sign_out_ends_one_session(engine: sa.Engine) -> None:
    add_user(engine, "ada")
    first, second = signed_in(engine, "ada").token, signed_in(engine, "ada").token
    with write_session(engine) as session:
        sign_out(session, token=first, now_ms=NOW)
        assert check_session(session, token=first, now_ms=NOW) is None
    assert check(engine, first) is None
    assert check(engine, second) is not None


@pytest.mark.parametrize("change", ["disable", "role"])
def test_a_changed_account_ends_all_its_sessions_at_once(engine: sa.Engine, change: str) -> None:
    ada = add_user(engine, "ada", "operator")
    ben = add_user(engine, "ben", "operator")
    tokens = [signed_in(engine, "ada").token for _ in range(2)]
    bens = signed_in(engine, "ben").token
    with write_session(engine) as session:
        assert check_session(session, token=tokens[0], now_ms=NOW) == ada
        if change == "disable":
            disable_user(session, user_id=ada.id, actor=CLI, now_ms=NOW)
        else:
            change_role(session, user_id=ada.id, role="approver", actor=CLI, now_ms=NOW)
        assert check_session(session, token=tokens[0], now_ms=NOW) is None
    assert [check(engine, token) for token in tokens] == [None, None]
    assert [peek(engine, token) for token in tokens] == [None, None]
    assert check(engine, bens) == ben


def test_getting_the_old_role_back_does_not_revive_a_session(engine: sa.Engine) -> None:
    ada = add_user(engine, "ada", "operator")
    old = signed_in(engine, "ada").token
    with write_session(engine) as session:
        change_role(session, user_id=ada.id, role="viewer", actor=CLI, now_ms=NOW)
        change_role(session, user_id=ada.id, role="operator", actor=CLI, now_ms=NOW)
    assert check(engine, old) is None
    assert check(engine, signed_in(engine, "ada").token) == ada


def test_setting_the_same_role_changes_nothing(engine: sa.Engine) -> None:
    ada = add_user(engine, "ada", "operator")
    token = signed_in(engine, "ada").token
    before = len(rows(engine, "audit"))
    with write_session(engine) as session:
        change_role(session, user_id=ada.id, role="operator", actor=CLI, now_ms=NOW)
    assert check(engine, token) == ada
    assert len(rows(engine, "audit")) == before
