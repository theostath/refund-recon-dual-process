"""The application database: its tables, and every change to a case.

Functions that take a `Session` never begin, commit or roll back, so that they also work inside a
DBOS datasource transaction. The caller's transaction must hold the write lock, as those of
`write_session` and of a DBOS datasource do.
"""

import re
import time
import uuid
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, cast

import sqlalchemy as sa
from sqlalchemy.dialects import sqlite
from sqlalchemy.engine.interfaces import DBAPIConnection
from sqlalchemy.orm import Session

from recon.config import QuestionSettings, RunSnapshot
from recon.domain import (
    CANCELABLE_STATES,
    FINAL_STATES,
    NO_ACTION_TYPES,
    Candidate,
    CaseState,
    CheckResult,
    Decision,
    Facts,
    Proposal,
    Reason,
    S1Result,
    case_workflow_id,
    question_workflow_id,
)
from recon.privacy_values import restore

BUSY_TIMEOUT_MS = 30_000

EVALUATION_START = "evaluation.start"  # the audited action that begins an evaluation

RunKind = Literal["full", "outside", "evaluation"]
Unavailable = Literal["open", "posted"]
QuestionProblem = Literal[
    "detector",
    "not_shown_to_models",
    "input_limit",
    "unknown_case",
    "too_large",
    "no_key",
    "budget",
    "replay",
    "provider",
    "no_reliable_answer",
    "expired",
    "internal",
]

_MINUTE_MS = 60_000
_DAY_MS = 86_400_000

_ACTOR = re.compile(r"(user|client|system|agent):.+|cli:local")


# Errors


class StoreError(Exception):
    """Base of the store's errors. All survive pickling, which DBOS uses to save them."""


class StateConflict(StoreError):
    """The case is not in an allowed state, or the review item is not the open one."""

    def __init__(self, message: str, state: str) -> None:
        """Keep the case's current state."""
        super().__init__(message)
        self.state = state

    def __reduce__(self) -> tuple[type["StateConflict"], tuple[str, str]]:
        """Rebuild with both arguments."""
        return type(self), (str(self), self.state)


class CaseUnavailable(StoreError):
    """The case is already open or posted in the book."""

    def __init__(self, case_id: str, why: Unavailable) -> None:
        """Keep the case and the reason."""
        super().__init__(f"case {case_id} is unavailable: {why}")
        self.case_id = case_id
        self.why = why

    def __reduce__(self) -> tuple[type["CaseUnavailable"], tuple[str, Unavailable]]:
        """Rebuild with both arguments."""
        return type(self), (self.case_id, self.why)


class NotFound(StoreError):
    """Unknown run, case, review item or book."""


class RunExists(StoreError):
    """The run ID is taken."""


class InvalidDecision(StoreError):
    """There is nothing to approve, or the candidate is not one the case lists."""


class InvalidActor(StoreError):
    """The actor is malformed, or may not do this."""


class BookLimitExceeded(StoreError):
    """Posting would take the book over its limit."""


class QuestionOpen(StoreError):
    """The person still waits for the answer to a question."""


class QuestionLimit(StoreError):
    """The person has asked as many questions as one may, about this case or today."""

    def __init__(self, limit: Literal["case", "day"]) -> None:
        """Name the limit."""
        super().__init__(f"the limit of questions for the {limit} is reached")
        self.limit = limit

    def __reduce__(self) -> tuple[type["QuestionLimit"], tuple[Literal["case", "day"]]]:
        """Rebuild with the limit."""
        return type(self), (self.limit,)


# Tables

metadata = sa.MetaData()


def _text(
    name: str,
    *keys: sa.ForeignKey,
    nullable: bool = False,
    primary_key: bool = False,
    unique: bool = False,
) -> sa.Column[str]:
    """A text column, `NOT NULL` unless said otherwise."""
    return sa.Column(
        name, sa.Text, *keys, nullable=nullable, primary_key=primary_key, unique=unique
    )


def _integer(
    name: str, *, nullable: bool = False, server_default: str | None = None
) -> sa.Column[int]:
    """An integer column, `NOT NULL` unless said otherwise."""
    return sa.Column(name, sa.Integer, nullable=nullable, server_default=server_default)


def _json(name: str, *, nullable: bool = True) -> sa.Column[Any]:
    """A JSON column in which `None` is SQL `NULL`."""
    return sa.Column(name, sa.JSON(none_as_null=True), nullable=nullable)


def _serial() -> sa.Column[int]:
    """An integer primary key."""
    return sa.Column("id", sa.Integer, primary_key=True)


books = sa.Table(
    "books",
    metadata,
    _serial(),
    _text("opened_by"),
    _integer("opened_at"),
    sqlite_autoincrement=True,
)

runs = sa.Table(
    "runs",
    metadata,
    _text("id", primary_key=True),
    _integer("book_id"),
    _text("kind"),
    _text("started_by"),
    _text("client_id", nullable=True),
    _json("snapshot", nullable=False),
    _text("split", nullable=True),
    _text("arm", nullable=True),
    _integer("repeat", nullable=True),
    _text("manifest_hash", nullable=True),
    _integer("created_at"),
)

cases = sa.Table(
    "cases",
    metadata,
    _text("run_id", sa.ForeignKey("runs.id"), primary_key=True),
    _text("case_id", primary_key=True),
    _integer("book_id"),
    _text("state"),
    _json("facts"),
    _json("s1_result"),
    _json("reasons"),
    _json("proposal"),
    _json("check_result"),
    _text("final_candidate_id", nullable=True),
    sa.Column("closed_without_person", sa.Boolean, nullable=False, server_default=sa.false()),
    _text("traceparent", nullable=True),
    _integer("active_ms", server_default="0"),
    _text("error", nullable=True),
    _integer("workflow_queued_at", nullable=True),
    _integer("created_at"),
    _integer("updated_at"),
)
sa.Index(
    "uq_cases_one_open",
    cases.c.book_id,
    cases.c.case_id,
    unique=True,
    sqlite_where=sa.text(f"state NOT IN ({', '.join(map(repr, sorted(FINAL_STATES)))})"),
)

# What the models see of a case, and what each placeholder in it stands for. `names` is for people
# only: it never goes into a span, a log, an outside answer or a DBOS step.
reductions = sa.Table(
    "reductions",
    metadata,
    _text("run_id", primary_key=True),
    _text("case_id", primary_key=True),
    _json("reduced_case", nullable=False),
    _json("names", nullable=False),
    _integer("created_at"),
)

review_items = sa.Table(
    "review_items",
    metadata,
    _text("id", primary_key=True),
    _text("run_id"),
    _text("case_id"),
    _text("previous_item_id", nullable=True),
    _text("cause"),
    _json("reasons", nullable=False),
    _text("proposed_candidate_id", nullable=True),
    _json("proposal"),
    _json("check_result"),
    _text("status"),
    _integer("created_at"),
)

decisions = sa.Table(
    "decisions",
    metadata,
    _text("review_item_id", primary_key=True),
    _text("kind"),
    _text("candidate_id", nullable=True),
    _text("decided_by"),
    _integer("decided_at"),
    _text("status"),
    _text("void_reason", nullable=True),
    _integer("workflow_queued_at", nullable=True),
    _integer("finished_at", nullable=True),
)

ledger = sa.Table(
    "ledger",
    metadata,
    _serial(),
    _integer("book_id"),
    _text("case_id"),
    _text("run_id"),
    _text("review_item_id"),
    _text("candidate_id"),
    _text("proposed_candidate_id", nullable=True),
    _text("correction_type"),
    _integer("amount_cents"),
    _text("counterparty", nullable=True),
    _text("target_record_id", nullable=True),
    _text("decided_by"),
    _integer("posted_at"),
    sqlite_autoincrement=True,
)
# An index, not a constraint, so that AC-5 can drop it.
sa.Index("uq_ledger_book_case", ledger.c.book_id, ledger.c.case_id, unique=True)

attempts = sa.Table(
    "attempts",
    metadata,
    _text("id", primary_key=True),
    _text("workflow_id"),
    _text("purpose"),
    _integer("turn"),
    _integer("revision"),
    _integer("output_try"),
    _text("request_hash"),
    _integer("attempt_number"),
    _text("run_id", nullable=True),
    _text("case_id", nullable=True),
    _integer("process_id"),
    _text("mode"),
    _text("client_id", nullable=True),
    _text("status"),
    _text("provider"),
    _text("model"),
    _text("served_model", nullable=True),
    _text("served_provider", nullable=True),
    _integer("input_tokens", nullable=True),
    _integer("output_tokens", nullable=True),
    _integer("reserve_nusd"),
    _integer("cost_nusd", nullable=True),
    _json("response"),
    _text("error", nullable=True),
    _integer("started_at"),
    _integer("finished_at", nullable=True),
    sa.UniqueConstraint(
        "workflow_id",
        "purpose",
        "turn",
        "revision",
        "output_try",
        "request_hash",
        "attempt_number",
    ),
)

# How long the request of a live attempt took. Without a row it is not known.
call_times = sa.Table(
    "call_times",
    metadata,
    _text("attempt_id", sa.ForeignKey("attempts.id"), primary_key=True),
    _integer("elapsed_ms"),
    _text("outcome"),
)

guardrail_events = sa.Table(
    "guardrail_events",
    metadata,
    _serial(),
    _text("run_id", nullable=True),
    _text("case_id", nullable=True),
    _text("place"),
    _text("rule"),
    _text("action"),
    _json("detail"),
    _integer("created_at"),
)

audit = sa.Table(
    "audit",
    metadata,
    _serial(),
    _integer("at"),
    _text("actor"),
    _text("action"),
    _text("target"),
    _json("detail"),
    # Positive IDs only: a `BEFORE INSERT` trigger sees -1 for an ID not yet assigned.
    sa.CheckConstraint("id > 0"),
    sqlite_autoincrement=True,
)

users = sa.Table(
    "users",
    metadata,
    _text("id", primary_key=True),
    _text("username", unique=True),
    _text("password_hash"),
    _text("role"),
    _integer("failed_logins", server_default="0"),
    _integer("locked_until_at", nullable=True),
    _integer("disabled_at", nullable=True),
    _integer("created_at"),
)

sessions = sa.Table(
    "sessions",
    metadata,
    _text("token_hash", primary_key=True),
    _text("user_id", sa.ForeignKey("users.id")),
    _integer("created_at"),
    _integer("last_seen_at"),
    _integer("expires_at"),
    _integer("ended_at", nullable=True),
)

clients = sa.Table(
    "clients",
    metadata,
    _text("id", primary_key=True),
    _text("name"),
    _text("owner_id", sa.ForeignKey("users.id")),
    _integer("created_at"),
    _integer("disabled_at", nullable=True),
)

tokens = sa.Table(
    "tokens",
    metadata,
    _text("token_hash", primary_key=True),
    _text("client_id", sa.ForeignKey("clients.id")),
    _text("interface"),
    _json("scopes", nullable=False),
    _integer("created_at"),
    _integer("expires_at"),
    _integer("revoked_at", nullable=True),
)

client_requests = sa.Table(
    "client_requests",
    metadata,
    _text("client_id", sa.ForeignKey("clients.id"), primary_key=True),
    _text("interface", primary_key=True),
    _text("request_key", primary_key=True),
    _text("content_hash"),
    _text("run_id", nullable=True),
    _text("case_id", nullable=True),
    _text("context_id", nullable=True),
    _text("outcome", nullable=True),
    _integer("reserve_nusd", server_default="0"),
    _integer("created_at"),
)

crash_points = sa.Table(
    "crash_points",
    metadata,
    _serial(),
    _text("name"),
    _text("case_id"),
    _text("system"),
    _text("armed_by"),
    _integer("armed_at"),
    _integer("cleared_at", nullable=True),
)

# What people ask about a case. `question` is as it was typed and `names` are for that person only:
# neither goes into a span, a log or a DBOS step. The answer has placeholders.
questions = sa.Table(
    "questions",
    metadata,
    _text("id", primary_key=True),
    _text("run_id"),
    _text("case_id"),
    _text("asked_by"),
    _integer("asked_at"),
    _text("question"),
    _text("state"),
    _text("kind", nullable=True),
    _text("answer", nullable=True),
    _json("sources"),
    _json("names"),
    _text("problem", nullable=True),
    _integer("case_read_at", nullable=True),
    _integer("answered_at", nullable=True),
    _integer("workflow_queued_at", nullable=True),
)

# `REPLACE` removes the old row without firing delete triggers, hence the third one.
_AUDIT_TRIGGERS = tuple(
    f"CREATE TRIGGER IF NOT EXISTS {name} BEFORE {event} ON audit {condition}"
    "BEGIN SELECT RAISE(ABORT, 'the audit log is append-only'); END"
    for name, event, condition in (
        ("audit_no_update", "UPDATE", ""),
        ("audit_no_delete", "DELETE", ""),
        ("audit_no_replace", "INSERT", "WHEN EXISTS (SELECT 1 FROM audit WHERE id = NEW.id) "),
    )
)


# Connections


def _configure(connection: DBAPIConnection, _record: object) -> None:
    """Give every new connection the same settings."""
    cursor = connection.cursor()
    cursor.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()


def make_engine(path: Path) -> sa.Engine:
    """Engine on a SQLite file; a DBOS datasource can use it too."""
    path.parent.mkdir(parents=True, exist_ok=True)
    engine = sa.create_engine(sa.URL.create("sqlite", database=str(path)), hide_parameters=True)
    sa.event.listen(engine, "connect", _configure)
    return engine


@contextmanager
def write_session(engine: sa.Engine, *, wait_ms: int = BUSY_TIMEOUT_MS) -> Iterator[Session]:
    """A transaction that takes the write lock at once; commits, or rolls back on an error.

    It fails if another writer keeps the lock for longer than `wait_ms`.
    """
    with Session(engine) as session, session.begin():
        connection = session.connection()
        if wait_ms == BUSY_TIMEOUT_MS:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
        else:
            connection.exec_driver_sql(f"PRAGMA busy_timeout={wait_ms}")
            try:
                connection.exec_driver_sql("BEGIN IMMEDIATE")
            finally:  # the connection goes back to the pool
                connection.exec_driver_sql(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
        yield session


@contextmanager
def read_session(engine: sa.Engine) -> Iterator[Session]:
    """One consistent view of the database, without the write lock; nothing is committed."""
    with Session(engine) as session:
        session.connection().exec_driver_sql("BEGIN")
        yield session


def init_db(engine: sa.Engine) -> None:
    """Create what is missing: tables, audit triggers and the first book."""
    with write_session(engine) as session:
        connection = session.connection()
        metadata.create_all(connection)
        for trigger in _AUDIT_TRIGGERS:
            connection.exec_driver_sql(trigger)
        if session.execute(sa.select(books.c.id).limit(1)).first() is None:
            session.execute(sa.insert(books).values(opened_by="system:init", opened_at=_now()))


# Helpers


def _now() -> int:
    """Milliseconds since 1970 UTC."""
    return time.time_ns() // 1_000_000


def _check_actor(actor: str) -> None:
    """Refuse an actor of no known kind."""
    if not _ACTOR.fullmatch(actor):
        raise InvalidActor(f"unknown kind of actor: {actor!r}")


def _changed(session: Session, statement: sa.Update | sqlite.Insert) -> bool:
    """Run a conditional statement and say whether it wrote a row."""
    result = cast("sa.CursorResult[Any]", session.execute(statement))
    return result.rowcount == 1


def _case(session: Session, run_id: str, case_id: str) -> sa.RowMapping:
    """The row of a case."""
    query = sa.select(cases).where(cases.c.run_id == run_id, cases.c.case_id == case_id)
    row = session.execute(query).mappings().first()
    if row is None:
        raise NotFound(f"no case {case_id} in run {run_id}")
    return row


def _item(session: Session, review_item_id: str) -> sa.RowMapping:
    """The row of a review item."""
    query = sa.select(review_items).where(review_items.c.id == review_item_id)
    row = session.execute(query).mappings().first()
    if row is None:
        raise NotFound(f"no review item {review_item_id}")
    return row


def _conflict(session: Session, run_id: str, case_id: str) -> StateConflict:
    """The error for a change that the case's present state does not allow."""
    state = str(_case(session, run_id, case_id)["state"])
    return StateConflict(f"not allowed for {case_workflow_id(run_id, case_id)} in {state}", state)


def _candidate(case: sa.RowMapping, candidate_id: str | None) -> Candidate | None:
    """The candidate of that ID in the case's saved facts."""
    if case["facts"] is None:
        return None
    facts = Facts.model_validate(case["facts"])
    return next((found for found in facts.candidates if found.id == candidate_id), None)


def _move(
    session: Session,
    run_id: str,
    case_id: str,
    *,
    sources: frozenset[str],
    state: CaseState,
    actor: str,
    where: Sequence[sa.ColumnElement[bool]] = (),
    values: Mapping[str, object] | None = None,
) -> bool:
    """Change a case's state in one conditional update, and audit it if a row changed."""
    statement = (
        sa.update(cases)
        .where(
            cases.c.run_id == run_id,
            cases.c.case_id == case_id,
            cases.c.state.in_(sorted(sources)),
            *where,
        )
        .values({**(values or {}), "state": state, "updated_at": _now()})
    )
    if not _changed(session, statement):
        return False
    write_audit(
        session, actor=actor, action=f"case.{state}", target=case_workflow_id(run_id, case_id)
    )
    return True


def _decision_is_queued(review_item_id: str) -> sa.ColumnElement[bool]:
    """Condition: this item's decision is waiting to be finished."""
    return sa.exists().where(
        decisions.c.review_item_id == review_item_id, decisions.c.status == "queued"
    )


def _open_item(
    session: Session,
    *,
    run_id: str,
    case_id: str,
    previous_item_id: str | None,
    cause: str,
    reasons: list[str],
    proposed_candidate_id: str | None,
    proposal: object,
    check_result: object,
) -> str:
    """Insert an open review item and give its ID."""
    item_id = uuid.uuid4().hex
    session.execute(
        sa.insert(review_items).values(
            id=item_id,
            run_id=run_id,
            case_id=case_id,
            previous_item_id=previous_item_id,
            cause=cause,
            reasons=reasons,
            proposed_candidate_id=proposed_candidate_id,
            proposal=proposal,
            check_result=check_result,
            status="open",
            created_at=_now(),
        )
    )
    return item_id


# Audit, books and runs


def write_audit(
    session: Session,
    *,
    actor: str,
    action: str,
    target: str,
    detail: dict[str, Any] | None = None,
) -> None:
    """Append one row to the audit log."""
    _check_actor(actor)
    session.execute(
        sa.insert(audit).values(at=_now(), actor=actor, action=action, target=target, detail=detail)
    )


def current_book(session: Session) -> int:
    """The book that runs and outside investigations use now."""
    book = session.scalar(sa.select(sa.func.max(books.c.id)))
    if book is None:
        raise NotFound("there is no book: the database has not been initialised")
    return int(book)


def open_book(session: Session, *, actor: str) -> int:
    """Open a new book, which becomes the current one."""
    _check_actor(actor)
    session.execute(sa.insert(books).values(opened_by=actor, opened_at=_now()))
    book = current_book(session)
    write_audit(session, actor=actor, action="book.open", target=f"book:{book}")
    return book


@dataclass(frozen=True)
class RunStart:
    """What `create_run` queued, and what it left out."""

    run_id: str
    book_id: int
    queued: tuple[str, ...]
    skipped: dict[str, Unavailable]


def _unavailable(session: Session, book_id: int, case_id: str) -> Unavailable | None:
    """Why a case cannot be started in a book, if it cannot."""
    posted = sa.exists().where(ledger.c.book_id == book_id, ledger.c.case_id == case_id)
    if session.scalar(sa.select(posted)):
        return "posted"
    is_open = sa.exists().where(
        cases.c.book_id == book_id,
        cases.c.case_id == case_id,
        cases.c.state.not_in(sorted(FINAL_STATES)),
    )
    return "open" if session.scalar(sa.select(is_open)) else None


def create_run(
    session: Session,
    *,
    run_id: str,
    kind: RunKind,
    started_by: str,
    snapshot: RunSnapshot,
    case_ids: Sequence[str],
    client_id: str | None = None,
    book_id: int | None = None,
    on_unavailable: Literal["skip", "refuse"] = "skip",
) -> RunStart:
    """Save a run, its settings and its cases, leaving out cases open or posted in the book."""
    _check_actor(started_by)
    taken = RunExists(f"run {run_id} exists")
    if session.scalar(sa.select(sa.exists().where(runs.c.id == run_id))):
        raise taken
    if book_id is None:
        book_id = current_book(session)
    elif not session.scalar(sa.select(sa.exists().where(books.c.id == book_id))):
        raise NotFound(f"no book {book_id}")

    # Every case is looked at before anything is written, so that a refusal writes nothing.
    queued: list[str] = []
    skipped: dict[str, Unavailable] = {}
    for case_id in dict.fromkeys(case_ids):
        why = _unavailable(session, book_id, case_id)
        if why is None:
            queued.append(case_id)
        elif on_unavailable == "refuse":
            raise CaseUnavailable(case_id, why)
        else:
            skipped[case_id] = why

    now = _now()
    insert = (
        sqlite.insert(runs)
        .values(
            id=run_id,
            book_id=book_id,
            kind=kind,
            started_by=started_by,
            client_id=client_id,
            snapshot=snapshot.model_dump(mode="json"),
            created_at=now,
        )
        .on_conflict_do_nothing(index_elements=[runs.c.id])
    )
    if not _changed(session, insert):
        raise taken
    for case_id in queued:
        session.execute(
            sa.insert(cases).values(
                run_id=run_id,
                case_id=case_id,
                book_id=book_id,
                state="queued",
                created_at=now,
                updated_at=now,
            )
        )
    write_audit(session, actor=started_by, action="run.start", target=run_id)
    return RunStart(run_id, book_id, tuple(queued), skipped)


def load_snapshot(session: Session, *, run_id: str) -> RunSnapshot:
    """The settings the run was started with."""
    saved = session.scalar(sa.select(runs.c.snapshot).where(runs.c.id == run_id))
    if saved is None:
        raise NotFound(f"no run {run_id}")
    return RunSnapshot.model_validate(saved)


# Personal data


def _may_be_shown(run: sa.RowMapping) -> bool:
    """Whether models and telemetry may get the texts of a run.

    They may if the run reduces them. A run that says it does not has to be an evaluation of the
    development split, and one that says nothing is from before the reduction.
    """
    reduces = run["snapshot"].get("reduce_personal_data")
    if reduces is False:
        return bool(run["kind"] == "evaluation" and run["split"] == "development")
    return reduces is True


def runs_to_show(session: Session, *, run_id: str | None = None) -> set[str]:
    """The runs whose texts models and telemetry may get, of all runs or of this one."""
    query = sa.select(runs.c.id, runs.c.kind, runs.c.split, runs.c.snapshot)
    if run_id is not None:
        query = query.where(runs.c.id == run_id)
    return {str(run["id"]) for run in session.execute(query).mappings() if _may_be_shown(run)}


def reduced_evaluations(session: Session) -> set[str]:
    """The manifest hashes of the evaluations whose calls without a run have only reduced texts.

    An evaluation from before the reduction did not audit whether it reduces.
    """
    query = sa.select(audit.c.target, audit.c.detail).where(audit.c.action == EVALUATION_START)
    return {
        str(row.target)
        for row in session.execute(query)
        if "reduce_personal_data" in (row.detail or {})
    }


def save_reduction(
    session: Session,
    *,
    run_id: str,
    case_id: str,
    reduced_case: Mapping[str, Any],
    names: Mapping[str, str],
) -> None:
    """Keep what the models see of a case, and what its placeholders stand for."""
    session.execute(
        sa.insert(reductions).values(
            run_id=run_id,
            case_id=case_id,
            reduced_case=dict(reduced_case),
            names=dict(names),
            created_at=_now(),
        )
    )


def load_names(session: Session, *, run_id: str, case_id: str) -> dict[str, str]:
    """What the placeholders of a case stand for, to show it to a person who is signed in."""
    query = sa.select(reductions.c.names).where(
        reductions.c.run_id == run_id, reductions.c.case_id == case_id
    )
    return dict(session.scalar(query) or {})


def open_cases(session: Session) -> list[tuple[str, str]]:
    """Run and case of each case that a worker would go on with."""
    query = sa.select(cases.c.run_id, cases.c.case_id).where(
        cases.c.state.in_(("queued", "investigating"))
    )
    return [(str(row.run_id), str(row.case_id)) for row in session.execute(query)]


# Investigation


def start_investigating(session: Session, *, run_id: str, case_id: str, actor: str) -> None:
    """Move a queued case to `investigating`."""
    _check_actor(actor)
    if not _move(
        session,
        run_id,
        case_id,
        sources=frozenset({"queued"}),
        state="investigating",
        actor=actor,
    ):
        raise _conflict(session, run_id, case_id)


def save_findings(
    session: Session,
    *,
    run_id: str,
    case_id: str,
    facts: Facts | None = None,
    s1: S1Result | None = None,
    reasons: Sequence[Reason] | None = None,
    proposal: Proposal | None = None,
    check: CheckResult | None = None,
) -> None:
    """Save what is known so far about a case under investigation; `None` changes nothing."""
    values: dict[str, object] = {"updated_at": _now()}
    for column, model in (
        ("facts", facts),
        ("s1_result", s1),
        ("proposal", proposal),
        ("check_result", check),
    ):
        if model is not None:
            values[column] = model.model_dump(mode="json")
    if reasons is not None:
        values["reasons"] = list(reasons)
    statement = (
        sa.update(cases)
        .where(
            cases.c.run_id == run_id,
            cases.c.case_id == case_id,
            cases.c.state == "investigating",
        )
        .values(values)
    )
    if not _changed(session, statement):
        raise _conflict(session, run_id, case_id)


def close_without_person(
    session: Session,
    *,
    run_id: str,
    case_id: str,
    state: CaseState,
    candidate_id: str | None,
    actor: str,
) -> None:
    """Close a case that needs no person, and mark it for spot checks."""
    if state not in ("closed_match", "closed_no_correction"):
        raise ValueError(f"a case cannot be closed without a person as {state}")
    _check_actor(actor)
    if not _move(
        session,
        run_id,
        case_id,
        sources=frozenset({"investigating"}),
        state=state,
        actor=actor,
        values={"final_candidate_id": candidate_id, "closed_without_person": True},
    ):
        raise _conflict(session, run_id, case_id)


def send_to_review(
    session: Session,
    *,
    run_id: str,
    case_id: str,
    cause: str,
    reasons: Sequence[Reason],
    proposed_candidate_id: str | None,
    proposal: Proposal | None = None,
    check: CheckResult | None = None,
    actor: str,
) -> str:
    """Give a case to a person, and return the ID of its review item."""
    _check_actor(actor)
    proposal_data = None if proposal is None else proposal.model_dump(mode="json")
    check_data = None if check is None else check.model_dump(mode="json")
    values: dict[str, object] = {"reasons": list(reasons)}
    if proposal_data is not None:
        values["proposal"] = proposal_data
    if check_data is not None:
        values["check_result"] = check_data
    if not _move(
        session,
        run_id,
        case_id,
        sources=frozenset({"investigating"}),
        state="in_review",
        actor=actor,
        values=values,
    ):
        raise _conflict(session, run_id, case_id)
    return _open_item(
        session,
        run_id=run_id,
        case_id=case_id,
        previous_item_id=None,
        cause=cause,
        reasons=list(reasons),
        proposed_candidate_id=proposed_candidate_id,
        proposal=proposal_data,
        check_result=check_data,
    )


def cancel_case(session: Session, *, run_id: str, case_id: str, actor: str) -> None:
    """Cancel a case that has no decision yet, and close its open review item."""
    _check_actor(actor)
    if not _move(
        session,
        run_id,
        case_id,
        sources=CANCELABLE_STATES,
        state="cancelled",
        actor=actor,
    ):
        raise _conflict(session, run_id, case_id)
    session.execute(
        sa.update(review_items)
        .where(
            review_items.c.run_id == run_id,
            review_items.c.case_id == case_id,
            review_items.c.status == "open",
        )
        .values(status="cancelled")
    )


# Decisions and posting


def queue_decision(
    session: Session, *, review_item_id: str, decision: Decision, actor: str
) -> None:
    """Record a person's decision on an open review item."""
    _check_actor(actor)
    if not actor.startswith("user:"):
        raise InvalidActor(f"only a person decides, not {actor!r}")
    item = _item(session, review_item_id)
    run_id, case_id = str(item["run_id"]), str(item["case_id"])
    case = _case(session, run_id, case_id)

    chosen: str | None = None
    if decision.kind != "reject":
        chosen = (
            decision.candidate_id if decision.kind == "replace" else item["proposed_candidate_id"]
        )
        if _candidate(case, chosen) is None:
            if case["state"] != "in_review" or item["status"] != "open":
                raise _conflict(session, run_id, case_id)
            raise InvalidDecision(f"the case lists no candidate {chosen!r}")

    item_is_open = sa.exists().where(
        review_items.c.id == review_item_id, review_items.c.status == "open"
    )
    if not _move(
        session,
        run_id,
        case_id,
        sources=frozenset({"in_review"}),
        state="decision_queued",
        actor=actor,
        where=[item_is_open],
    ):
        raise _conflict(session, run_id, case_id)
    session.execute(
        sa.update(review_items).where(review_items.c.id == review_item_id).values(status="decided")
    )
    session.execute(
        sa.insert(decisions).values(
            review_item_id=review_item_id,
            kind=decision.kind,
            candidate_id=chosen,
            decided_by=actor,
            decided_at=_now(),
            status="queued",
        )
    )


def finish_decision(
    session: Session, *, review_item_id: str, limit_cents: int, actor: str
) -> CaseState:
    """Carry out a queued decision, posting to the ledger if it moves money.

    `BookLimitExceeded` is raised before anything is written, so the caller can go on to
    `void_decision` in the same transaction. Permissions are the caller's to check first.
    """
    _check_actor(actor)
    if actor.startswith("agent:"):
        raise InvalidActor("an agent cannot post")
    item = _item(session, review_item_id)
    run_id, case_id = str(item["run_id"]), str(item["case_id"])
    case = _case(session, run_id, case_id)
    query = sa.select(decisions).where(decisions.c.review_item_id == review_item_id)
    decision = session.execute(query).mappings().first()
    if case["state"] != "decision_queued" or decision is None or decision["status"] != "queued":
        raise _conflict(session, run_id, case_id)

    book_id = int(case["book_id"])
    in_ledger = sa.exists().where(ledger.c.book_id == book_id, ledger.c.case_id == case_id)
    where = [_decision_is_queued(review_item_id)]
    candidate: Candidate | None = None
    state: CaseState
    if decision["kind"] == "reject":
        state = "closed_rejected"
    else:
        candidate = _candidate(case, decision["candidate_id"])
        if candidate is None:
            raise InvalidDecision(f"the case lists no candidate {decision['candidate_id']!r}")
        if candidate.type in NO_ACTION_TYPES or candidate.type == "insufficient_evidence":
            state = "closed_no_correction"
        elif session.scalar(sa.select(in_ledger)):
            state = "already_posted"
        else:
            state = "posted"
            total = (
                sa.select(sa.func.coalesce(sa.func.sum(ledger.c.amount_cents), 0))
                .where(ledger.c.book_id == book_id)
                .scalar_subquery()
            )
            where += [~in_ledger, total + candidate.amount_cents <= limit_cents]

    if not _move(
        session,
        run_id,
        case_id,
        sources=frozenset({"decision_queued"}),
        state=state,
        actor=actor,
        where=where,
        values={"final_candidate_id": None if candidate is None else candidate.id},
    ):
        # The state and the decision were right just above, so the limit refused it.
        if state == "posted":
            raise BookLimitExceeded(f"book {book_id} would go over {limit_cents} cents")
        raise _conflict(session, run_id, case_id)

    now = _now()
    if state == "posted" and candidate is not None:
        session.execute(
            sa.insert(ledger).values(
                book_id=book_id,
                case_id=case_id,
                run_id=run_id,
                review_item_id=review_item_id,
                candidate_id=candidate.id,
                proposed_candidate_id=item["proposed_candidate_id"],
                correction_type=candidate.type,
                amount_cents=candidate.amount_cents,
                counterparty=candidate.counterparty,
                target_record_id=candidate.target_record_id,
                decided_by=decision["decided_by"],
                posted_at=now,
            )
        )
    session.execute(
        sa.update(decisions)
        .where(decisions.c.review_item_id == review_item_id)
        .values(status="done", finished_at=now)
    )
    return state


def void_decision(session: Session, *, review_item_id: str, reason: str, actor: str) -> str:
    """Refuse a queued decision, and return the ID of the new review item for the case."""
    _check_actor(actor)
    item = _item(session, review_item_id)
    run_id, case_id = str(item["run_id"]), str(item["case_id"])
    if not _move(
        session,
        run_id,
        case_id,
        sources=frozenset({"decision_queued"}),
        state="in_review",
        actor=actor,
        where=[_decision_is_queued(review_item_id)],
    ):
        raise _conflict(session, run_id, case_id)
    session.execute(
        sa.update(decisions)
        .where(decisions.c.review_item_id == review_item_id)
        .values(status="void", void_reason=reason, finished_at=_now())
    )
    return _open_item(
        session,
        run_id=run_id,
        case_id=case_id,
        previous_item_id=review_item_id,
        cause=reason,
        reasons=item["reasons"],
        proposed_candidate_id=item["proposed_candidate_id"],
        proposal=item["proposal"],
        check_result=item["check_result"],
    )


# Work that DBOS does not have yet


def starts_without_workflow(session: Session) -> list[tuple[str, str]]:
    """Run and case of each queued case not yet marked as given to DBOS."""
    query = (
        sa.select(cases.c.run_id, cases.c.case_id)
        .where(cases.c.state == "queued", cases.c.workflow_queued_at.is_(None))
        .order_by(cases.c.created_at, cases.c.run_id, cases.c.case_id)
    )
    return [(str(row.run_id), str(row.case_id)) for row in session.execute(query)]


def decisions_without_workflow(session: Session) -> list[str]:
    """Review item of each queued decision not yet marked as given to DBOS."""
    query = (
        sa.select(decisions.c.review_item_id)
        .where(decisions.c.status == "queued", decisions.c.workflow_queued_at.is_(None))
        .order_by(decisions.c.decided_at, decisions.c.review_item_id)
    )
    return [str(item_id) for item_id in session.scalars(query)]


def mark_start_queued(session: Session, *, run_id: str, case_id: str) -> None:
    """Note that DBOS has the case's workflow; the first time is kept."""
    statement = (
        sa.update(cases)
        .where(cases.c.run_id == run_id, cases.c.case_id == case_id)
        .values(workflow_queued_at=sa.func.coalesce(cases.c.workflow_queued_at, _now()))
    )
    if not _changed(session, statement):
        raise NotFound(f"no case {case_id} in run {run_id}")


def mark_decision_queued(session: Session, *, review_item_id: str) -> None:
    """Note that DBOS has the decision's workflow; the first time is kept."""
    statement = (
        sa.update(decisions)
        .where(decisions.c.review_item_id == review_item_id)
        .values(workflow_queued_at=sa.func.coalesce(decisions.c.workflow_queued_at, _now()))
    )
    if not _changed(session, statement):
        raise NotFound(f"no decision on review item {review_item_id}")


# Questions about a case


@dataclass(frozen=True)
class Question:
    """What the person who asked may read; the answer has its names back."""

    id: str
    asked_at: int
    question: str
    state: str
    kind: str | None
    answer: str | None
    sources: tuple[str, ...]
    problem: str | None
    case_read_at: int | None
    answered_at: int | None


@dataclass(frozen=True)
class QuestionsLeft:
    """How many more questions a person may ask about a case, and today."""

    case: int
    day: int


def _open_since(limits: QuestionSettings) -> int:
    """A question that was asked at this time or before is not open any more."""
    return _now() - limits.open_minutes * _MINUTE_MS


def _of_person(run_id: str, case_id: str, asked_by: str) -> sa.ColumnElement[bool]:
    """Condition: a question of this person about this case."""
    columns = questions.c
    return sa.and_(
        columns.run_id == run_id, columns.case_id == case_id, columns.asked_by == asked_by
    )


def save_question(
    session: Session,
    *,
    run_id: str,
    case_id: str,
    asked_by: str,
    question: str,
    limits: QuestionSettings,
) -> str:
    """Save a person's question and give its ID, unless one is open or a limit is reached."""
    _check_actor(asked_by)
    _case(session, run_id, case_id)
    columns = questions.c
    is_open = sa.exists().where(
        columns.asked_by == asked_by,
        columns.state == "queued",
        columns.asked_at > _open_since(limits),
    )
    if session.scalar(sa.select(is_open)):
        raise QuestionOpen("this person has an open question")
    left = questions_left(session, run_id=run_id, case_id=case_id, asked_by=asked_by, limits=limits)
    if left.case == 0:
        raise QuestionLimit("case")
    if left.day == 0:
        raise QuestionLimit("day")
    question_id = uuid.uuid4().hex
    session.execute(
        sa.insert(questions).values(
            id=question_id,
            run_id=run_id,
            case_id=case_id,
            asked_by=asked_by,
            asked_at=_now(),
            question=question,
            state="queued",
        )
    )
    write_audit(
        session, actor=asked_by, action="question.ask", target=case_workflow_id(run_id, case_id)
    )
    return question_id


def questions_left(
    session: Session, *, run_id: str, case_id: str, asked_by: str, limits: QuestionSettings
) -> QuestionsLeft:
    """What a person may still ask. A question that failed without a call does not count."""
    columns = questions.c
    failed = sa.or_(
        columns.state == "failed",
        sa.and_(columns.state == "queued", columns.asked_at <= _open_since(limits)),
    )
    called = sa.exists().where(attempts.c.workflow_id == question_workflow_id("") + columns.id)

    def count(*where: sa.ColumnElement[bool]) -> int:
        query = sa.select(sa.func.count()).select_from(questions)
        return int(session.scalar(query.where(sa.or_(sa.not_(failed), called), *where)) or 0)

    now = _now()
    midnight = now - now % _DAY_MS
    today = (
        columns.asked_by == asked_by,
        columns.asked_at >= midnight,
        columns.asked_at < midnight + _DAY_MS,
    )
    return QuestionsLeft(
        case=max(0, limits.per_case - count(_of_person(run_id, case_id, asked_by))),
        day=max(0, limits.per_day - count(*today)),
    )


def read_questions(
    session: Session, *, run_id: str, case_id: str, asked_by: str, limits: QuestionSettings
) -> tuple[Question, ...]:
    """A person's own questions about a case, oldest first."""
    query = (
        sa.select(questions)
        .where(_of_person(run_id, case_id, asked_by))
        .order_by(questions.c.asked_at, sa.text("questions.rowid"))
    )
    open_since = _open_since(limits)
    found = []
    for row in session.execute(query).mappings():
        expired = row["state"] == "queued" and row["asked_at"] <= open_since
        found.append(
            Question(
                id=row["id"],
                asked_at=row["asked_at"],
                question=row["question"],
                state="failed" if expired else row["state"],
                kind=row["kind"],
                answer=None
                if row["answer"] is None
                else restore(row["answer"], row["names"] or {}),
                sources=tuple(row["sources"] or ()),
                problem="expired" if expired else row["problem"],
                case_read_at=row["case_read_at"],
                answered_at=row["answered_at"],
            )
        )
    return tuple(found)


@dataclass(frozen=True)
class WaitingQuestion:
    """A question for the worker. Its text is as it was typed, so no step may give it."""

    id: str
    run_id: str
    case_id: str
    asked_by: str
    question: str


def load_waiting_question(session: Session, *, question_id: str) -> WaitingQuestion | None:
    """The question, or `None` if it has ended."""
    columns = questions.c
    query = sa.select(*(columns[name] for name in WaitingQuestion.__dataclass_fields__)).where(
        columns.id == question_id, columns.state == "queued"
    )
    row = session.execute(query).mappings().first()
    return None if row is None else WaitingQuestion(**row)


def question_is_open(session: Session, *, question_id: str, limits: QuestionSettings) -> bool:
    """Whether the person still waits for this question."""
    columns = questions.c
    is_open = sa.exists().where(
        columns.id == question_id,
        columns.state == "queued",
        columns.asked_at > _open_since(limits),
    )
    return bool(session.scalar(sa.select(is_open)))


@dataclass(frozen=True)
class Answered:
    """An earlier question with its answer, which has the placeholders of its own `names`."""

    question: str
    answer: str
    names: Mapping[str, str]


def last_answered(
    session: Session, *, run_id: str, case_id: str, asked_by: str, count: int
) -> tuple[Answered, ...]:
    """The last questions of a person about a case that have an answer, oldest first."""
    columns = questions.c
    query = (
        sa.select(columns.question, columns.answer, columns.names)
        .where(_of_person(run_id, case_id, asked_by), columns.state == "answered")
        .order_by(columns.asked_at.desc(), sa.text("questions.rowid DESC"))
        .limit(count)
    )
    newest_first = session.execute(query).all()
    return tuple(Answered(row.question, row.answer, row.names or {}) for row in newest_first[::-1])


def save_question_names(session: Session, *, question_id: str, names: Mapping[str, str]) -> None:
    """Note that the case was read now, and what the placeholders of the answer will stand for."""
    session.execute(
        sa.update(questions)
        .where(questions.c.id == question_id)
        .values(names=dict(names), case_read_at=_now())
    )


def save_answer(
    session: Session,
    *,
    question_id: str,
    kind: str,
    answer: str,
    sources: Sequence[str],
    limits: QuestionSettings,
) -> bool:
    """End a question with its answer, or as expired if that comes too late."""
    statement = (
        sa.update(questions)
        .where(
            questions.c.id == question_id,
            questions.c.state == "queued",
            questions.c.asked_at > _open_since(limits),
        )
        .values(
            state="answered", kind=kind, answer=answer, sources=list(sources), answered_at=_now()
        )
    )
    if _changed(session, statement):
        return True
    save_failure(session, question_id=question_id, problem="expired")
    return False


def save_failure(session: Session, *, question_id: str, problem: QuestionProblem) -> bool:
    """End a question without an answer, unless it has ended."""
    statement = (
        sa.update(questions)
        .where(questions.c.id == question_id, questions.c.state == "queued")
        .values(state="failed", problem=problem, answered_at=_now())
    )
    return _changed(session, statement)


def questions_without_workflow(session: Session) -> tuple[str, ...]:
    """Each waiting question not yet marked as given to DBOS, oldest first."""
    query = (
        sa.select(questions.c.id)
        .where(questions.c.state == "queued", questions.c.workflow_queued_at.is_(None))
        .order_by(questions.c.asked_at, sa.text("questions.rowid"))
    )
    return tuple(str(question_id) for question_id in session.scalars(query))


def mark_question_queued(session: Session, *, question_id: str) -> None:
    """Note that DBOS has the question's workflow; the first time is kept."""
    statement = (
        sa.update(questions)
        .where(questions.c.id == question_id)
        .values(workflow_queued_at=sa.func.coalesce(questions.c.workflow_queued_at, _now()))
    )
    if not _changed(session, statement):
        raise NotFound(f"no question {question_id}")


def questions_to_show(session: Session) -> set[str]:
    """The questions about runs whose texts models and telemetry may get."""
    shown = runs_to_show(session)
    query = sa.select(questions.c.id, questions.c.run_id)
    return {str(row.id) for row in session.execute(query) if row.run_id in shown}
