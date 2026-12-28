"""Accounts, password hashes, sign-in and the lock (section 6)."""

import base64
import hashlib
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest
import sqlalchemy as sa
from t06_support import (
    CHEAP,
    CLI,
    MINUTE,
    NOW,
    PASSWORD,
    ROLES,
    SECOND,
    WRONG,
    actor_of,
    add_user,
    attempt,
    dump,
    printed,
    rows,
    signed_in,
)

from recon import store
from recon.domain import Role
from recon.identity import (
    DEFAULT_SCRYPT,
    ScryptParams,
    SignedIn,
    SignInRefused,
    User,
    UserExists,
    change_role,
    check_session,
    create_user,
    disable_user,
    find_user,
    hash_password,
    list_users,
    sign_in,
    verify_password,
)
from recon.permissions import PermissionDenied
from recon.store import NotFound, read_session, write_session

LOCK = 15 * MINUTE


def fail(engine: sa.Engine, times: int, at: int = NOW) -> None:
    """Sign in with a wrong password several times."""
    for _ in range(times):
        assert isinstance(attempt(engine, "ada", WRONG, at), SignInRefused)


# Hashes


@pytest.mark.parametrize("params", [CHEAP, ScryptParams(n=32, r=2, p=3)])
def test_a_hash_is_scrypt_with_its_parameters(params: ScryptParams) -> None:
    stored = hash_password(PASSWORD, params)
    name, n, r, p, salt, key = stored.split("$")
    assert (name, int(n), int(r), int(p)) == ("scrypt", params.n, params.r, params.p)
    raw_salt, raw_key = base64.b64decode(salt), base64.b64decode(key)
    assert len(raw_salt) >= 16
    assert len(raw_key) >= 32
    assert raw_key == hashlib.scrypt(
        PASSWORD.encode(), salt=raw_salt, n=params.n, r=params.r, p=params.p, dklen=len(raw_key)
    )
    assert verify_password(PASSWORD, stored) is True
    assert verify_password(WRONG, stored) is False


def test_the_salt_is_random() -> None:
    hashes = {hash_password(PASSWORD, CHEAP) for _ in range(20)}
    assert len({stored.split("$")[4] for stored in hashes}) == 20
    assert len({stored.split("$")[5] for stored in hashes}) == 20


def test_the_real_defaults(scrypt_calls: list[tuple[int, int, int, int]]) -> None:
    """At least the cheapest of OWASP's equivalent settings: n=2**14, r=8, p=5."""
    stored = hash_password(PASSWORD)
    assert [call[:3] for call in scrypt_calls] == [
        (DEFAULT_SCRYPT.n, DEFAULT_SCRYPT.r, DEFAULT_SCRYPT.p)
    ]
    assert DEFAULT_SCRYPT.n >= 2**14
    assert DEFAULT_SCRYPT.r >= 8
    assert DEFAULT_SCRYPT.n * DEFAULT_SCRYPT.r * DEFAULT_SCRYPT.p >= 2**14 * 8 * 5
    assert verify_password(PASSWORD, stored) is True
    assert verify_password(WRONG, stored) is False


# Accounts


@pytest.mark.parametrize("role", ROLES)
def test_an_account_is_created(engine: sa.Engine, role: str) -> None:
    with write_session(engine) as session:
        user = create_user(
            session,
            username="ada",
            password=PASSWORD,
            role=role,
            actor=CLI,
            params=CHEAP,
            now_ms=NOW,
        )
    assert user == User(id=user.id, username="ada", role=role, created_at=NOW, disabled_at=None)
    (saved,) = rows(engine, "users")
    assert (saved["id"], saved["username"], saved["role"]) == (user.id, "ada", role)
    assert str(saved["password_hash"]).startswith("scrypt$16$1$1$")
    with read_session(engine) as session:
        assert find_user(session, username="ada") == user
        assert find_user(session, username="ben") is None


def test_accounts_are_listed_by_name(engine: sa.Engine) -> None:
    added = {name: add_user(engine, name) for name in ("cleo", "ada", "ben")}
    with read_session(engine) as session:
        assert list_users(session) == (added["ada"], added["ben"], added["cleo"])


@pytest.mark.parametrize(
    "username",
    ["", "Ada", "a b", "ada\n", "-ada", "ada:1", "a" * 65, "\u0430da"],
    ids=["empty", "capital", "space", "newline", "dash-first", "colon", "too-long", "cyrillic"],
)
def test_a_bad_username_is_refused(engine: sa.Engine, username: str) -> None:
    before = dump(engine)
    with pytest.raises(ValueError), write_session(engine) as session:
        create_user(session, username=username, password=PASSWORD, role="viewer", actor=CLI)
    assert dump(engine) == before


def test_the_longest_username_is_accepted(engine: sa.Engine) -> None:
    assert add_user(engine, "a" * 64).username == "a" * 64


def test_an_unknown_role_is_refused(engine: sa.Engine) -> None:
    user = add_user(engine, "ada")
    before = dump(engine)
    with pytest.raises(ValueError, match="root"), write_session(engine) as session:
        create_user(session, username="ben", password=PASSWORD, role="root", actor=CLI)
    with pytest.raises(ValueError, match="root"), write_session(engine) as session:
        change_role(session, user_id=user.id, role="root", actor=CLI)
    assert dump(engine) == before


def test_a_password_has_twelve_characters_or_more(engine: sa.Engine) -> None:
    short, enough = "Tr0ub4dor&3", "Tr0ub4dor&3x"
    assert (len(short), len(enough)) == (11, 12)
    with pytest.raises(ValueError) as caught, write_session(engine) as session:
        create_user(session, username="ada", password=short, role="viewer", actor=CLI, params=CHEAP)
    assert short not in printed(caught.value)
    assert rows(engine, "users") == []
    with write_session(engine) as session:
        create_user(
            session, username="ada", password=enough, role="viewer", actor=CLI, params=CHEAP
        )
    assert isinstance(attempt(engine, "ada", enough), SignedIn)


def test_a_taken_name_is_refused_without_showing_a_hash(engine: sa.Engine) -> None:
    """A raw database error would print the statement's parameters, with the hash."""
    add_user(engine, "ada")
    before = dump(engine)
    with pytest.raises(UserExists) as caught:
        add_user(engine, "ada", "admin")
    assert dump(engine) == before
    assert "scrypt$" not in printed(caught.value)
    assert PASSWORD not in printed(caught.value)


def test_an_unknown_account_is_not_found(engine: sa.Engine) -> None:
    with write_session(engine) as session:
        with pytest.raises(NotFound):
            disable_user(session, user_id="nobody", actor=CLI)
        with pytest.raises(NotFound):
            change_role(session, user_id="nobody", role="viewer", actor=CLI)


@pytest.mark.parametrize("action", ["create", "disable", "role"])
def test_only_an_admin_manages_accounts(engine: sa.Engine, action: str) -> None:
    target = add_user(engine, "target", "viewer")
    users = {role: add_user(engine, role.replace("_", "-"), role) for role in ROLES}
    former = add_user(engine, "former", "admin")
    with write_session(engine) as session:
        disable_user(session, user_id=former.id, actor=CLI)

    def act(actor: str) -> None:
        with write_session(engine) as session:
            if action == "create":
                create_user(
                    session,
                    username="new",
                    password=PASSWORD,
                    role="admin",
                    actor=actor,
                    params=CHEAP,
                )
            elif action == "disable":
                disable_user(session, user_id=target.id, actor=actor)
            else:
                change_role(session, user_id=target.id, role="admin", actor=actor)

    before = dump(engine)
    refused = [actor_of(user) for role, user in users.items() if role != "admin"]
    for actor in (*refused, actor_of(former), "client:x", "system:worker", "agent:x", "user:x"):
        with pytest.raises(PermissionDenied):
            act(actor)
    assert dump(engine) == before
    act(actor_of(users["admin"]))
    assert dump(engine)["users"] != before["users"]


@pytest.mark.parametrize("role", ROLES)
def test_an_admin_cannot_change_their_own_role(engine: sa.Engine, role: Role) -> None:
    """Above all not to senior approver. Not even setting the same role is allowed."""
    ann = add_user(engine, "ann", "admin")
    token = signed_in(engine, "ann").token
    before = dump(engine)
    with write_session(engine) as session:
        with pytest.raises(PermissionDenied) as caught:
            change_role(session, user_id=ann.id, role=role, actor=actor_of(ann), now_ms=NOW)
        assert caught.value.code == "own_role"
        assert str(caught.value).strip()
        assert ann.id not in str(caught.value)
    # The transaction was committed, so the refusal itself wrote nothing, not even an audit row.
    assert dump(engine) == before
    with read_session(engine) as session:
        assert check_session(session, token=token, touch=False, now_ms=NOW) == ann


@pytest.mark.parametrize("role", [role for role in ROLES if role != "admin"])
def test_nobody_else_can_change_their_own_role(engine: sa.Engine, role: Role) -> None:
    user = add_user(engine, "ada", role)
    before = dump(engine)
    with write_session(engine) as session, pytest.raises(PermissionDenied) as caught:
        change_role(session, user_id=user.id, role="admin", actor=actor_of(user), now_ms=NOW)
    assert caught.value.code == "role"
    assert dump(engine) == before


@pytest.mark.parametrize("by", ["another admin", "command line"])
def test_someone_else_can_change_an_admins_role(engine: sa.Engine, by: str) -> None:
    ann, bea = add_user(engine, "ann", "admin"), add_user(engine, "bea", "admin")
    actor = actor_of(bea) if by == "another admin" else CLI
    with write_session(engine) as session:
        change_role(session, user_id=ann.id, role="senior_approver", actor=actor, now_ms=NOW)
        changed = find_user(session, username="ann")
    assert changed is not None
    assert changed.role == "senior_approver"


# Sign-in


def test_sign_in(engine: sa.Engine) -> None:
    user = add_user(engine, "ada", "approver")
    result = signed_in(engine, "ada")
    assert result.user == user
    assert len(rows(engine, "sessions")) == 1


def test_sign_in_uses_the_stored_parameters(engine: sa.Engine) -> None:
    """Changing the default does not lock out older accounts."""
    add_user(engine, "ada")
    with write_session(engine) as session:
        result = sign_in(
            session,
            username="ada",
            password=PASSWORD,
            params=ScryptParams(n=32, r=2, p=1),
            now_ms=NOW,
        )
    assert isinstance(result, SignedIn)


def test_every_refusal_looks_and_costs_the_same(
    engine: sa.Engine, scrypt_calls: list[tuple[int, int, int, int]]
) -> None:
    """The work is counted in hash calls and their cost, not timed."""
    for name in ("ada", "locked", "disabled"):
        add_user(engine, name)
    for _ in range(5):
        attempt(engine, "locked", WRONG)
    with write_session(engine) as session:
        disabled = find_user(session, username="disabled")
        assert disabled is not None
        disable_user(session, user_id=disabled.id, actor=CLI, now_ms=NOW)

    outcomes: dict[str, SignedIn | SignInRefused] = {}
    work: dict[str, list[tuple[int, int, int, int]]] = {}
    for label, username, password in (
        ("unknown name", "nobody", PASSWORD),
        ("wrong password", "ada", WRONG),
        ("locked", "locked", PASSWORD),
        ("locked, wrong password", "locked", WRONG),
        ("disabled", "disabled", PASSWORD),
        ("disabled, wrong password", "disabled", WRONG),
        ("success", "ada", PASSWORD),
    ):
        scrypt_calls.clear()
        outcomes[label] = attempt(engine, username, password)
        work[label] = list(scrypt_calls)

    assert isinstance(outcomes.pop("success"), SignedIn)
    refusals = list(outcomes.values())
    assert isinstance(refusals[0], SignInRefused)
    assert refusals[0].message.strip()
    assert all(refusal == refusals[0] for refusal in refusals)
    assert len({repr(refusal) for refusal in refusals}) == 1
    assert [call[:3] for call in work["success"]] == [(16, 1, 1)]
    assert all(calls == work["success"] for calls in work.values())
    assert len(rows(engine, "sessions")) == 1


@pytest.mark.parametrize(
    ("username", "password"),
    [("ada", "\ud800" * 12), ("\ud800", PASSWORD), ("", PASSWORD), ("ada", ""), ("ada\0", "\0")],
    ids=["surrogate-password", "surrogate-name", "no-name", "no-password", "nul"],
)
def test_odd_input_is_an_ordinary_refusal(engine: sa.Engine, username: str, password: str) -> None:
    """JSON can carry a lone surrogate; the encoding error would hold the password."""
    add_user(engine, "ada")
    assert attempt(engine, username, password) == attempt(engine, "nobody", WRONG)


# The lock


def test_four_failures_do_not_lock(engine: sa.Engine) -> None:
    add_user(engine, "ada")
    fail(engine, 4)
    signed_in(engine, "ada")


def test_the_fifth_failure_locks(engine: sa.Engine) -> None:
    add_user(engine, "ada")
    add_user(engine, "ben")
    fail(engine, 5)
    assert isinstance(attempt(engine, "ada"), SignInRefused)
    assert rows(engine, "sessions") == []
    signed_in(engine, "ben")


@pytest.mark.parametrize(("offset", "locked"), [(-1, True), (0, False), (1, False)])
def test_the_lock_lasts_fifteen_minutes_from_the_fifth_failure(
    engine: sa.Engine, offset: int, locked: bool
) -> None:
    add_user(engine, "ada")
    for minute in range(5):
        fail(engine, 1, NOW + minute * MINUTE)
    end = NOW + 4 * MINUTE + LOCK
    assert isinstance(attempt(engine, "ada", at=end + offset), SignInRefused) is locked


def test_attempts_during_the_lock_do_not_extend_it(engine: sa.Engine) -> None:
    add_user(engine, "ada")
    fail(engine, 5)
    fail(engine, 7, NOW + LOCK - SECOND)
    assert isinstance(attempt(engine, "ada", at=NOW + LOCK - 1), SignInRefused)
    signed_in(engine, "ada", NOW + LOCK)


def test_the_count_starts_again_after_a_lock(engine: sa.Engine) -> None:
    add_user(engine, "ada")
    fail(engine, 5)
    after = NOW + LOCK
    fail(engine, 4, after)
    signed_in(engine, "ada", after)
    fail(engine, 5, after)
    assert isinstance(attempt(engine, "ada", at=after + LOCK - 1), SignInRefused)


def test_a_success_resets_the_count(engine: sa.Engine) -> None:
    add_user(engine, "ada")
    for _ in range(3):
        fail(engine, 4)
        signed_in(engine, "ada")
    fail(engine, 5)
    assert isinstance(attempt(engine, "ada"), SignInRefused)


@pytest.fixture
def engines(engine: sa.Engine, tmp_path: Path) -> Iterator[tuple[sa.Engine, sa.Engine]]:
    """Two engines on one database, so that racing threads share no connection."""
    second = store.make_engine(tmp_path / "application.sqlite")
    yield engine, second
    second.dispose()


@pytest.mark.parametrize(("attempts", "rounds"), [(5, 8), (12, 3)])
def test_parallel_failures_are_all_counted(
    engines: tuple[sa.Engine, sa.Engine], attempts: int, rounds: int
) -> None:
    """Exactly five guesses are looked at, however many arrive together."""
    first = engines[0]
    for number in range(rounds):
        username = f"ada{number}"
        user = add_user(first, username)
        barrier = Barrier(attempts, timeout=30)

        def guess(
            index: int, username: str = username, barrier: Barrier = barrier
        ) -> SignedIn | SignInRefused:
            barrier.wait()
            return attempt(engines[index % 2], username, WRONG)

        with ThreadPoolExecutor(attempts) as pool:
            results = list(pool.map(guess, range(attempts)))
        assert all(isinstance(result, SignInRefused) for result in results)
        causes = [
            row["detail"]
            for row in rows(first, "audit")
            if row["action"] == "session.refused" and row["target"] == actor_of(user)
        ]
        assert causes.count({"cause": "wrong_password"}) == 5
        assert causes.count({"cause": "locked"}) == attempts - 5
        assert isinstance(attempt(first, username), SignInRefused)


def test_without_a_clock_the_system_clock_is_used(engine: sa.Engine) -> None:
    before = time.time_ns() // 1_000_000
    with write_session(engine) as session:
        user = create_user(
            session, username="ada", password=PASSWORD, role="viewer", actor=CLI, params=CHEAP
        )
        result = sign_in(session, username="ada", password=PASSWORD, params=CHEAP)
    after = time.time_ns() // 1_000_000
    assert before <= user.created_at <= after
    assert isinstance(result, SignedIn)
    assert before <= result.expires_at - 8 * 60 * MINUTE <= after
