"""Shared builders for the people and clients tests. Cases go through the public store functions."""

import traceback
import uuid
from collections.abc import Collection, Sequence

import sqlalchemy as sa

from recon import store
from recon.clients import Client, NewToken, create_client, issue_token
from recon.config import Limits, Settings
from recon.domain import Candidate, Facts, Reason, Role
from recon.identity import ScryptParams, SignedIn, SignInRefused, User, create_user, sign_in
from recon.store import write_session

SECOND = 1_000
MINUTE = 60 * SECOND
HOUR = 60 * MINUTE
DAY = 24 * HOUR
NOW = 1_780_000_000_000

CLI = "cli:local"
WORKER = "system:worker"
SOMEONE_ELSE = "user:someone-else"
PASSWORD = "correct horse battery"
WRONG = "incorrect horse battery"
CHEAP = ScryptParams(n=16, r=1, p=1)

ROLES: tuple[Role, ...] = ("viewer", "operator", "approver", "senior_approver", "admin")


def rows(engine: sa.Engine, table: str) -> list[dict[str, object]]:
    """All rows of a table."""
    with engine.connect() as connection:
        found = connection.execute(sa.select(store.metadata.tables[table]))
        return [dict(row) for row in found.mappings()]


def dump(engine: sa.Engine) -> dict[str, list[str]]:
    """The whole database, in a form that can be compared."""
    return {name: sorted(map(repr, rows(engine, name))) for name in store.metadata.tables}


def actor_of(user: User) -> str:
    """The user as an actor."""
    return f"user:{user.id}"


def printed(error: BaseException) -> str:
    """Everything that a log would show of an error, with its causes."""
    return "".join(traceback.format_exception(error)) + repr(error)


def add_user(engine: sa.Engine, username: str, role: Role = "viewer") -> User:
    """Create an account with PASSWORD and a cheap hash."""
    with write_session(engine) as session:
        return create_user(
            session,
            username=username,
            password=PASSWORD,
            role=role,
            actor=CLI,
            params=CHEAP,
            now_ms=NOW,
        )


def attempt(
    engine: sa.Engine, username: str, password: str = PASSWORD, at: int = NOW
) -> SignedIn | SignInRefused:
    """Try to sign in, in its own transaction."""
    with write_session(engine) as session:
        return sign_in(session, username=username, password=password, params=CHEAP, now_ms=at)


def signed_in(engine: sa.Engine, username: str, at: int = NOW) -> SignedIn:
    """Sign in with the right password."""
    result = attempt(engine, username, at=at)
    assert isinstance(result, SignedIn)
    return result


def add_client(engine: sa.Engine, owner: User, name: str = "helper") -> Client:
    """Create a client."""
    with write_session(engine) as session:
        return create_client(session, name=name, owner_id=owner.id, actor=CLI, now_ms=NOW)


def add_token(
    engine: sa.Engine,
    client: Client,
    scopes: Collection[str] = ("cases:read",),
    interface: str = "mcp",
) -> NewToken:
    """Issue a token at NOW."""
    with write_session(engine) as session:
        return issue_token(
            session,
            client_id=client.id,
            interface=interface,
            scopes=scopes,
            actor=CLI,
            now_ms=NOW,
        )


def make_facts(case_id: str, amount_cents: int) -> Facts:
    """Facts with one correction and the fallback."""
    return Facts(
        case_id=case_id,
        differences={"refund": -amount_cents},
        day_counts={},
        candidates=(
            Candidate(
                id="c-low",
                type="refund_too_low",
                record_ids=("refund-1",),
                amount_cents=amount_cents,
                counterparty="customer",
            ),
            Candidate(
                id="c-none",
                type="insufficient_evidence",
                record_ids=(),
                amount_cents=0,
                counterparty=None,
            ),
        ),
        amount_at_stake_cents=amount_cents,
        clear_match=False,
        supported_no_action=frozenset(),
    )


def place(
    engine: sa.Engine,
    *,
    amount_cents: int | None = 4_000,
    reasons: Sequence[Reason] = (),
    cause: str = "proposal",
    started_by: str = SOMEONE_ELSE,
    client_id: str | None = None,
    high_value_cents: int = 50_000,
) -> str:
    """Bring a new case in a new run to a person; no amount means no saved facts."""
    run_id, case_id = f"run-{uuid.uuid4().hex}", f"case-{uuid.uuid4().hex}"
    settings = Settings(limits=Limits(high_value_cents=high_value_cents))
    with write_session(engine) as session:
        store.create_run(
            session,
            run_id=run_id,
            kind="full" if client_id is None else "outside",
            started_by=started_by,
            snapshot=settings.snapshot(),
            case_ids=[case_id],
            client_id=client_id,
        )
        store.start_investigating(session, run_id=run_id, case_id=case_id, actor=WORKER)
        if amount_cents is not None:
            facts = make_facts(case_id, amount_cents)
            store.save_findings(session, run_id=run_id, case_id=case_id, facts=facts)
        return store.send_to_review(
            session,
            run_id=run_id,
            case_id=case_id,
            cause=cause,
            reasons=reasons,
            proposed_candidate_id=None if amount_cents is None else "c-low",
            actor=WORKER,
        )
