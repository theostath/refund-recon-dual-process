"""Clients of the outside interfaces, their tokens, and what a token allows (section 7)."""

import uuid
from collections.abc import Collection
from dataclasses import dataclass, field
from typing import Any, Literal, cast, get_args

import sqlalchemy as sa
from sqlalchemy.orm import Session

from recon import store
from recon.domain import Scope
from recon.identity import NAME_PATTERN, clock_ms, hash_token, new_token
from recon.permissions import PermissionDenied, require, scope_allows

Interface = Literal["mcp", "a2a"]

_TOKEN_MS = 30 * 24 * 60 * 60_000
_REFUSAL = "The token is missing or not valid."


@dataclass(frozen=True)
class Client:
    """A program that acts for a person."""

    id: str
    name: str
    owner_id: str
    created_at: int
    disabled_at: int | None


@dataclass(frozen=True)
class NewToken:
    """A token just issued; it is given out here and nowhere else."""

    client_id: str
    interface: Interface
    scopes: frozenset[Scope]
    expires_at: int
    token: str = field(repr=False)


@dataclass(frozen=True)
class Grant:
    """What one request may do; do not keep it, since it can change at any time."""

    client_id: str
    owner_id: str
    interface: Interface
    scopes: frozenset[Scope]


class TokenRefused(Exception):
    """The token does not work; the message never says why."""

    def __init__(self) -> None:
        """Always the same message."""
        super().__init__(_REFUSAL)

    def __reduce__(self) -> tuple[type["TokenRefused"], tuple[()]]:
        """Rebuild without arguments."""
        return type(self), ()


def _check_interface(interface: str) -> None:
    """Refuse an interface that does not exist."""
    if interface not in get_args(Interface):
        raise ValueError(f"unknown interface: {interface!r}")


def _check_client(session: Session, client_id: str) -> None:
    """Refuse an unknown client."""
    known = sa.exists().where(store.clients.c.id == client_id)
    if not session.scalar(sa.select(known)):
        raise store.NotFound(f"no client {client_id}")


def create_client(
    session: Session, *, name: str, owner_id: str, actor: str, now_ms: int | None = None
) -> Client:
    """Create a client for an active person."""
    require(session, actor=actor, action="manage_clients")
    if not NAME_PATTERN.fullmatch(name):
        raise ValueError(
            "a client name is 1 to 64 of a-z, 0-9, '.', '_' and '-', and starts with a-z or 0-9"
        )
    owner = session.execute(
        sa.select(store.users.c.disabled_at).where(store.users.c.id == owner_id)
    ).first()
    if owner is None:
        raise store.NotFound(f"no user {owner_id}")
    if owner.disabled_at is not None:
        raise ValueError("the owner of a client must be an active account")

    client = Client(
        id=uuid.uuid4().hex,
        name=name,
        owner_id=owner_id,
        created_at=clock_ms(now_ms),
        disabled_at=None,
    )
    session.execute(
        sa.insert(store.clients).values(
            id=client.id, name=name, owner_id=owner_id, created_at=client.created_at
        )
    )
    store.write_audit(
        session,
        actor=actor,
        action="client.create",
        target=f"client:{client.id}",
        detail={"owner": f"user:{owner_id}"},
    )
    return client


def list_clients(session: Session) -> tuple[Client, ...]:
    """Every client, by name and then ID."""
    query = sa.select(store.clients).order_by(store.clients.c.name, store.clients.c.id)
    return tuple(Client(**row) for row in session.execute(query).mappings())


def issue_token(
    session: Session,
    *,
    client_id: str,
    interface: str,
    scopes: Collection[str],
    actor: str,
    now_ms: int | None = None,
) -> NewToken:
    """Issue a token for one interface, valid for 30 days."""
    require(session, actor=actor, action="manage_clients")
    _check_interface(interface)
    wanted = frozenset(scopes)
    if not wanted:
        raise ValueError("a token needs at least one scope")
    unknown = wanted - frozenset(get_args(Scope))
    if unknown:
        raise ValueError(f"unknown scope: {', '.join(map(repr, sorted(unknown)))}")
    _check_client(session, client_id)

    now = clock_ms(now_ms)
    issued = NewToken(
        client_id=client_id,
        interface=cast("Interface", interface),
        scopes=cast("frozenset[Scope]", wanted),
        expires_at=now + _TOKEN_MS,
        token=new_token(),
    )
    session.execute(
        sa.insert(store.tokens).values(
            token_hash=hash_token(issued.token),
            client_id=client_id,
            interface=interface,
            scopes=sorted(wanted),
            created_at=now,
            expires_at=issued.expires_at,
        )
    )
    store.write_audit(
        session,
        actor=actor,
        action="token.issue",
        target=f"client:{client_id}",
        detail={"interface": interface, "scopes": sorted(wanted), "expires_at": issued.expires_at},
    )
    return issued


def revoke_tokens(
    session: Session,
    *,
    client_id: str,
    actor: str,
    interface: str | None = None,
    now_ms: int | None = None,
) -> int:
    """End a client's live tokens, all or those of one interface, and count them."""
    require(session, actor=actor, action="manage_clients")
    if interface is not None:
        _check_interface(interface)
    _check_client(session, client_id)

    now = clock_ms(now_ms)
    statement = (
        sa.update(store.tokens)
        .where(
            store.tokens.c.client_id == client_id,
            store.tokens.c.revoked_at.is_(None),
            store.tokens.c.expires_at > now,
        )
        .values(revoked_at=now)
    )
    if interface is not None:
        statement = statement.where(store.tokens.c.interface == interface)
    count = cast("sa.CursorResult[Any]", session.execute(statement)).rowcount
    if count:
        store.write_audit(
            session,
            actor=actor,
            action="token.revoke",
            target=f"client:{client_id}",
            detail={"count": count},
        )
    return count


def authorize(
    session: Session,
    *,
    token: str | None,
    interface: str,
    scope: str | None = None,
    now_ms: int | None = None,
) -> Grant:
    """Check a request's token, and its owner's role now; call it for every request and event."""
    if token is None:
        raise TokenRefused
    query = (
        sa.select(
            store.tokens.c.client_id,
            store.tokens.c.scopes,
            store.clients.c.owner_id,
            store.users.c.role,
        )
        .join(store.clients, store.clients.c.id == store.tokens.c.client_id)
        .join(store.users, store.users.c.id == store.clients.c.owner_id)
        .where(
            store.tokens.c.token_hash == hash_token(token),
            store.tokens.c.interface == interface,
            store.tokens.c.revoked_at.is_(None),
            store.tokens.c.expires_at > clock_ms(now_ms),
            store.clients.c.disabled_at.is_(None),
            store.users.c.disabled_at.is_(None),
        )
    )
    row = session.execute(query).first()
    if row is None:
        raise TokenRefused

    working = frozenset(found for found in row.scopes if scope_allows(found, row.role))
    if scope is not None:
        if scope not in row.scopes:
            raise PermissionDenied("scope")
        if scope not in working:
            raise PermissionDenied("role")
    return Grant(
        client_id=row.client_id,
        owner_id=row.owner_id,
        interface=cast("Interface", interface),
        scopes=cast("frozenset[Scope]", working),
    )
