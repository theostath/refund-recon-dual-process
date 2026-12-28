"""Local accounts, password hashes, sign-in with its lock, and console sessions."""

import base64
import hashlib
import hmac
import re
import secrets
import time
import uuid
from dataclasses import dataclass, field
from typing import cast, get_args

import sqlalchemy as sa
from sqlalchemy.orm import Session

from recon import store
from recon.domain import Role
from recon.permissions import PermissionDenied, require

NAME_PATTERN = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
MIN_PASSWORD_CHARS = 12

_MAX_FAILURES = 5
_LOCK_MS = 15 * 60_000
_IDLE_MS = 30 * 60_000
_SESSION_MS = 8 * 60 * 60_000
_SALT_BYTES = 16
_KEY_BYTES = 32
_TOKEN_BYTES = 32
_REFUSAL = "The name or the password is wrong, or the account cannot sign in."
_SYSTEM = "system:identity"


@dataclass(frozen=True)
class ScryptParams:
    """The cost settings of scrypt."""

    n: int
    r: int
    p: int


# One of OWASP's equivalent scrypt settings.
DEFAULT_SCRYPT = ScryptParams(n=2**14, r=8, p=5)


@dataclass(frozen=True)
class User:
    """An account, without its secrets."""

    id: str
    username: str
    role: Role
    created_at: int
    disabled_at: int | None


@dataclass(frozen=True)
class SignedIn:
    """A new session; the token is given out here and nowhere else."""

    user: User
    token: str = field(repr=False)
    expires_at: int


@dataclass(frozen=True)
class SignInRefused:
    """A refused sign-in, which says nothing about why."""

    message: str


class UserExists(Exception):
    """The username is taken."""


# Clock and tokens


def clock_ms(now_ms: int | None) -> int:
    """The given time, or else the system clock, in milliseconds since 1970 UTC."""
    return time.time_ns() // 1_000_000 if now_ms is None else now_ms


def new_token() -> str:
    """A random token of 32 bytes, safe in URLs and headers."""
    return secrets.token_urlsafe(_TOKEN_BYTES)


def hash_token(token: str) -> str:
    """The form in which a token is stored and looked up."""
    # `surrogatepass` lets any string be hashed, so that an odd one is simply unknown.
    return hashlib.sha256(token.encode("utf-8", "surrogatepass")).hexdigest()


# Passwords


def _derive(password: str, salt: bytes, params: ScryptParams, length: int) -> bytes:
    """Run scrypt once."""
    # A surrogate encodes to bytes that no valid password has, and raises no error that holds it.
    return hashlib.scrypt(
        password.encode("utf-8", "surrogatepass"),
        salt=salt,
        n=params.n,
        r=params.r,
        p=params.p,
        # OpenSSL's need, with room to spare: its default stops at 32 MiB.
        maxmem=128 * params.r * (params.n + params.p + 2) + 1_048_576,
        dklen=length,
    )


def hash_password(password: str, params: ScryptParams | None = None) -> str:
    """Hash a password with a new salt, and keep the parameters beside the hash."""
    params = params or DEFAULT_SCRYPT
    salt = secrets.token_bytes(_SALT_BYTES)
    key = _derive(password, salt, params, _KEY_BYTES)
    encoded = (base64.b64encode(part).decode("ascii") for part in (salt, key))
    return "$".join(("scrypt", str(params.n), str(params.r), str(params.p), *encoded))


def verify_password(password: str, stored: str) -> bool:
    """Whether the password matches a stored hash; a damaged hash matches nothing."""
    try:
        name, n, r, p, salt_text, key_text = stored.split("$")
        params = ScryptParams(int(n), int(r), int(p))
        salt = base64.b64decode(salt_text, validate=True)
        key = base64.b64decode(key_text, validate=True)
        if name != "scrypt" or len(salt) < _SALT_BYTES or len(key) < _KEY_BYTES:
            return False
        found = _derive(password, salt, params, len(key))
    except (ValueError, OverflowError):
        return False
    return hmac.compare_digest(found, key)


# Accounts


def _user(row: sa.RowMapping) -> User:
    """The account of a row."""
    return User(
        id=row["id"],
        username=row["username"],
        role=cast("Role", row["role"]),
        created_at=row["created_at"],
        disabled_at=row["disabled_at"],
    )


def _check_role(role: str) -> None:
    """Refuse a role that does not exist."""
    if role not in get_args(Role):
        raise ValueError(f"unknown role: {role!r}")


def _by_name(session: Session, username: str) -> sa.RowMapping | None:
    """The row of a username; a string that cannot be one has none."""
    if not NAME_PATTERN.fullmatch(username):
        return None
    query = sa.select(store.users).where(store.users.c.username == username)
    return session.execute(query).mappings().first()


def _by_id(session: Session, user_id: str) -> sa.RowMapping:
    """The row of an account."""
    query = sa.select(store.users).where(store.users.c.id == user_id)
    row = session.execute(query).mappings().first()
    if row is None:
        raise store.NotFound(f"no user {user_id}")
    return row


def _update_user(session: Session, user_id: str, **values: object) -> None:
    """Change columns of an account."""
    session.execute(sa.update(store.users).where(store.users.c.id == user_id).values(values))


def _end_sessions(session: Session, user_id: str, now: int) -> None:
    """End every session of an account for good."""
    session.execute(
        sa.update(store.sessions)
        .where(store.sessions.c.user_id == user_id, store.sessions.c.ended_at.is_(None))
        .values(ended_at=now)
    )


def create_user(
    session: Session,
    *,
    username: str,
    password: str,
    role: str,
    actor: str,
    params: ScryptParams | None = None,
    now_ms: int | None = None,
) -> User:
    """Create an account."""
    require(session, actor=actor, action="manage_users")
    _check_role(role)
    # Neither message repeats the input: people type passwords into the wrong field.
    if not NAME_PATTERN.fullmatch(username):
        raise ValueError(
            "a username is 1 to 64 of a-z, 0-9, '.', '_' and '-', and starts with a-z or 0-9"
        )
    if len(password) < MIN_PASSWORD_CHARS:
        raise ValueError(f"a password has at least {MIN_PASSWORD_CHARS} characters")
    if _by_name(session, username) is not None:
        raise UserExists(f"the username {username} is taken")

    user = User(
        id=uuid.uuid4().hex,
        username=username,
        role=cast("Role", role),
        created_at=clock_ms(now_ms),
        disabled_at=None,
    )
    session.execute(
        sa.insert(store.users).values(
            id=user.id,
            username=username,
            password_hash=hash_password(password, params),
            role=role,
            created_at=user.created_at,
        )
    )
    store.write_audit(
        session, actor=actor, action="user.create", target=f"user:{user.id}", detail={"role": role}
    )
    return user


def find_user(session: Session, *, username: str) -> User | None:
    """The account with this username, if there is one."""
    row = _by_name(session, username)
    return None if row is None else _user(row)


def list_users(session: Session) -> tuple[User, ...]:
    """Every account, by username."""
    query = sa.select(store.users).order_by(store.users.c.username)
    return tuple(_user(row) for row in session.execute(query).mappings())


def disable_user(session: Session, *, user_id: str, actor: str, now_ms: int | None = None) -> None:
    """Disable an account and end its sessions."""
    require(session, actor=actor, action="manage_users")
    if _by_id(session, user_id)["disabled_at"] is not None:
        return
    now = clock_ms(now_ms)
    _update_user(session, user_id, disabled_at=now)
    _end_sessions(session, user_id, now)
    store.write_audit(session, actor=actor, action="user.disable", target=f"user:{user_id}")


def change_role(
    session: Session, *, user_id: str, role: str, actor: str, now_ms: int | None = None
) -> None:
    """Give someone else's account another role, and end its sessions."""
    require(session, actor=actor, action="manage_users")
    if actor == f"user:{user_id}":
        raise PermissionDenied("own_role")
    _check_role(role)
    old = _by_id(session, user_id)["role"]
    if old == role:
        return
    _update_user(session, user_id, role=role)
    _end_sessions(session, user_id, clock_ms(now_ms))
    store.write_audit(
        session,
        actor=actor,
        action="user.role",
        target=f"user:{user_id}",
        detail={"from": old, "to": role},
    )


# Sign-in and sessions


def _refuse(session: Session, target: str, cause: str) -> SignInRefused:
    """Record why a sign-in was refused, and say nothing about it to the caller."""
    store.write_audit(
        session, actor=_SYSTEM, action="session.refused", target=target, detail={"cause": cause}
    )
    return SignInRefused(_REFUSAL)


def sign_in(
    session: Session,
    *,
    username: str,
    password: str,
    params: ScryptParams | None = None,
    now_ms: int | None = None,
) -> SignedIn | SignInRefused:
    """Check a password and start a session.

    A refusal is returned, not raised, so that the failure count and the audit row are kept.
    """
    now = clock_ms(now_ms)
    row = _by_name(session, username)
    # Exactly one scrypt call follows, whatever is wrong.
    if row is None:
        _derive(password, secrets.token_bytes(_SALT_BYTES), params or DEFAULT_SCRYPT, _KEY_BYTES)
        return _refuse(session, "user:unknown", "unknown_name")
    matches = verify_password(password, row["password_hash"])

    user_id = str(row["id"])
    name = f"user:{user_id}"
    if row["disabled_at"] is not None:
        return _refuse(session, name, "disabled")
    locked_until = row["locked_until_at"]
    if locked_until is not None and now < locked_until:
        return _refuse(session, name, "locked")
    if not matches:
        # The count starts again once a lock is over.
        failures = (0 if locked_until is not None else row["failed_logins"]) + 1
        _update_user(
            session,
            user_id,
            failed_logins=failures,
            locked_until_at=now + _LOCK_MS if failures >= _MAX_FAILURES else None,
        )
        return _refuse(session, name, "wrong_password")

    _update_user(session, user_id, failed_logins=0, locked_until_at=None)
    token = new_token()
    expires_at = now + _SESSION_MS
    session.execute(
        sa.insert(store.sessions).values(
            token_hash=hash_token(token),
            user_id=user_id,
            created_at=now,
            last_seen_at=now,
            expires_at=expires_at,
        )
    )
    store.write_audit(session, actor=name, action="session.sign_in", target=name)
    return SignedIn(user=_user(row), token=token, expires_at=expires_at)


def _live_session(session: Session, token_hash: str, now: int) -> User | None:
    """The user of a session that has not ended, gone idle or expired."""
    query = (
        sa.select(store.users)
        .join(store.sessions, store.sessions.c.user_id == store.users.c.id)
        .where(
            store.sessions.c.token_hash == token_hash,
            store.sessions.c.ended_at.is_(None),
            store.sessions.c.expires_at > now,
            store.sessions.c.last_seen_at > now - _IDLE_MS,
            store.users.c.disabled_at.is_(None),
        )
    )
    row = session.execute(query).mappings().first()
    return None if row is None else _user(row)


def check_session(
    session: Session, *, token: str, touch: bool = True, now_ms: int | None = None
) -> User | None:
    """The user of a session token; `touch` counts the check as activity."""
    now = clock_ms(now_ms)
    token_hash = hash_token(token)
    user = _live_session(session, token_hash, now)
    if user is not None and touch:
        session.execute(
            sa.update(store.sessions)
            .where(store.sessions.c.token_hash == token_hash)
            .values(last_seen_at=sa.func.max(store.sessions.c.last_seen_at, now))
        )
    return user


def sign_out(session: Session, *, token: str, now_ms: int | None = None) -> None:
    """End one session; an unknown or ended one is left alone."""
    now = clock_ms(now_ms)
    token_hash = hash_token(token)
    user = _live_session(session, token_hash, now)
    if user is None:
        return
    session.execute(
        sa.update(store.sessions)
        .where(store.sessions.c.token_hash == token_hash)
        .values(ended_at=now)
    )
    name = f"user:{user.id}"
    store.write_audit(session, actor=name, action="session.sign_out", target=name)
