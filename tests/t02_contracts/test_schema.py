"""Connections, tables, unique keys and the append-only audit log."""

import sqlite3
import time
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from t02_support import APPROVE, APPROVER, OPERATOR, dump, finish, place, rows, start_run

from recon import store
from recon.domain import FINAL_STATES, Decision

# Columns as in INTERFACE.md. "!" marks NOT NULL without a default.
COLUMNS = {
    "books": "id opened_by! opened_at!",
    "runs": "id! book_id! kind! started_by! client_id snapshot! split arm repeat manifest_hash "
    "created_at!",
    "cases": "run_id! case_id! book_id! state! facts s1_result reasons proposal check_result "
    "final_candidate_id closed_without_person traceparent active_ms error workflow_queued_at "
    "created_at! updated_at!",
    "review_items": "id! run_id! case_id! previous_item_id cause! reasons! proposed_candidate_id "
    "proposal check_result status! created_at!",
    "decisions": "review_item_id! kind! candidate_id decided_by! decided_at! status! void_reason "
    "workflow_queued_at finished_at",
    "ledger": "id book_id! case_id! run_id! review_item_id! candidate_id! proposed_candidate_id "
    "correction_type! amount_cents! counterparty target_record_id decided_by! posted_at!",
    "attempts": "id! workflow_id! purpose! turn! revision! output_try! request_hash! "
    "attempt_number! run_id case_id process_id! mode! client_id status! provider! model! "
    "served_model served_provider input_tokens output_tokens reserve_nusd! cost_nusd response "
    "error started_at! finished_at",
    "guardrail_events": "id run_id case_id place! rule! action! detail created_at!",
    "audit": "id at! actor! action! target! detail",
    "users": "id! username! password_hash! role! failed_logins locked_until_at disabled_at "
    "created_at!",
    "sessions": "token_hash! user_id! created_at! last_seen_at! expires_at! ended_at",
    "clients": "id! name! owner_id! created_at! disabled_at",
    "tokens": "token_hash! client_id! interface! scopes! created_at! expires_at! revoked_at",
    "client_requests": "client_id! interface! request_key! content_hash! run_id case_id "
    "context_id outcome reserve_nusd created_at!",
    "crash_points": "id name! case_id! system! armed_by! armed_at! cleared_at",
    "questions": "id! run_id! case_id! asked_by! asked_at! question! state! kind answer sources "
    "names problem case_read_at answered_at workflow_queued_at",
}
ACTORS = {
    "books": "opened_by",
    "runs": "started_by",
    "decisions": "decided_by",
    "ledger": "decided_by",
    "audit": "actor",
    "crash_points": "armed_by",
    "questions": "asked_by",
}

USER: dict[str, object] = {
    "id": "u-1",
    "username": "ada",
    "password_hash": "scrypt$...",
    "role": "approver",
    "created_at": 1,
}
CLIENT: dict[str, object] = {"id": "k-1", "name": "Agent", "owner_id": "u-1", "created_at": 1}
SESSION: dict[str, object] = {
    "token_hash": "h-1",
    "user_id": "u-1",
    "created_at": 1,
    "last_seen_at": 1,
    "expires_at": 2,
}
TOKEN: dict[str, object] = {
    "token_hash": "h-1",
    "client_id": "k-1",
    "interface": "mcp",
    "scopes": ["cases:read"],
    "created_at": 1,
    "expires_at": 2,
}
REQUEST: dict[str, object] = {
    "client_id": "k-1",
    "interface": "mcp",
    "request_key": "r-1",
    "content_hash": "abc",
    "created_at": 1,
}
ATTEMPT: dict[str, object] = {
    "id": "a-1",
    "workflow_id": "case:run-1:case-1",
    "purpose": "investigate",
    "turn": 1,
    "revision": 0,
    "output_try": 0,
    "request_hash": "abc",
    "attempt_number": 1,
    "process_id": 42,
    "mode": "replay",
    "status": "started",
    "provider": "openrouter",
    "model": "anthropic/claude-haiku-5.5",
    "reserve_nusd": 9_000_000_000,
    "started_at": 1,
}
GUARDRAIL: dict[str, object] = {
    "place": "tools",
    "rule": "unlinked_record",
    "action": "violation",
    "detail": {"record": "booking-9"},
    "created_at": 1,
}
CRASH: dict[str, object] = {
    "name": "mid_model_call",
    "case_id": "case-1",
    "system": "s2",
    "armed_by": OPERATOR,
    "armed_at": 1,
}


def insert(engine: sa.Engine, table: str, *values: dict[str, object]) -> None:
    """Insert rows directly, as later tasks may."""
    with store.write_session(engine) as session:
        for row in values:
            session.execute(sa.insert(store.metadata.tables[table]).values(**row))


@pytest.fixture
def people(engine: sa.Engine) -> sa.Engine:
    """Database with one user and one client."""
    insert(engine, "users", USER)
    insert(engine, "clients", CLIENT)
    return engine


@pytest.mark.parametrize("table", COLUMNS)
def test_table_columns(engine: sa.Engine, table: str) -> None:
    actual = {column["name"]: column for column in sa.inspect(engine).get_columns(table)}
    expected = {name.rstrip("!"): name.endswith("!") for name in COLUMNS[table].split()}
    assert set(expected) - set(actual) == set()
    for name, column in actual.items():
        defined = store.metadata.tables[table].c[name]
        required = not (
            column["nullable"]
            or column["default"] is not None
            or defined.default is not None
            or defined.autoincrement is True
            or (defined.primary_key and isinstance(defined.type, sa.Integer))
        )
        assert required == expected.get(name, False), name
    assert getattr(store, table) is store.metadata.tables[table]


@pytest.mark.parametrize(("table", "column"), ACTORS.items())
def test_actors_are_not_foreign_keys(engine: sa.Engine, table: str, column: str) -> None:
    keys = sa.inspect(engine).get_foreign_keys(table)
    assert column not in {name for key in keys for name in key["constrained_columns"]}


def test_every_connection_has_the_same_settings(engine: sa.Engine) -> None:
    with engine.connect() as first, engine.connect() as second, engine.connect() as third:
        for connection in (first, second, third):
            assert connection.exec_driver_sql("PRAGMA journal_mode").scalar() == "wal"
            assert connection.exec_driver_sql("PRAGMA busy_timeout").scalar() == 30_000
            assert connection.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1


def test_foreign_keys_hold(engine: sa.Engine) -> None:
    with pytest.raises(IntegrityError):
        insert(engine, "sessions", SESSION | {"user_id": "nobody"})


def test_init_db_can_be_repeated(engine: sa.Engine, db_path: Path) -> None:
    place(engine)
    before = dump(engine)
    store.init_db(engine)
    again = store.make_engine(db_path)
    store.init_db(again)
    assert dump(again) == before
    assert len(before["books"]) == 1
    again.dispose()


def test_write_session_locks_before_it_writes(engine: sa.Engine, db_path: Path) -> None:
    """A lock taken only at the first write would let two callers act on the same old state."""
    other = sqlite3.connect(db_path, timeout=0, isolation_level=None)
    with store.write_session(engine) as session:
        session.execute(sa.text("SELECT 1"))
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            other.execute("BEGIN IMMEDIATE")
    other.execute("BEGIN IMMEDIATE")
    other.execute("ROLLBACK")
    other.close()


def test_readers_and_a_writer_do_not_block_each_other(engine: sa.Engine) -> None:
    with store.read_session(engine) as reader:
        count = sa.select(sa.func.count()).select_from(store.metadata.tables["audit"])
        before = reader.scalar(count)
        with store.write_session(engine) as writer:
            store.write_audit(writer, actor="cli:local", action="test", target="x")
            with store.read_session(engine) as other:
                assert other.scalar(count) == before
    with store.read_session(engine) as reader:
        assert reader.scalar(count) == (before or 0) + 1


def test_write_session_rolls_back(engine: sa.Engine) -> None:
    before = dump(engine)
    with pytest.raises(RuntimeError, match="boom"), store.write_session(engine) as session:
        store.write_audit(session, actor="cli:local", action="test", target="x")
        raise RuntimeError("boom")
    assert dump(engine) == before


@pytest.mark.parametrize(
    ("table", "row"),
    [
        ("sessions", SESSION),
        ("tokens", TOKEN),
        ("client_requests", REQUEST),
        ("attempts", ATTEMPT),
        ("guardrail_events", GUARDRAIL),
        ("crash_points", CRASH),
    ],
)
def test_rows_of_later_tasks_are_kept(
    people: sa.Engine, table: str, row: dict[str, object]
) -> None:
    insert(people, table, row)
    (saved,) = rows(people, table)
    assert {name: saved[name] for name in row} == row


def test_defaults(people: sa.Engine) -> None:
    insert(people, "attempts", ATTEMPT)
    insert(people, "client_requests", REQUEST)
    place(people)
    (user,), (attempt,) = rows(people, "users"), rows(people, "attempts")
    (request,), (case,) = rows(people, "client_requests"), rows(people, "cases")
    assert (user["failed_logins"], user["locked_until_at"], user["disabled_at"]) == (0, None, None)
    assert attempt["cost_nusd"] is None  # "cost unknown", never zero
    assert request["reserve_nusd"] == 0
    assert case["closed_without_person"] is False
    assert (case["active_ms"], case["traceparent"], case["error"]) == (0, None, None)


@pytest.mark.parametrize(
    ("table", "row", "allowed"),
    [
        ("users", USER | {"id": "u-2"}, {"id": "u-2", "username": "bob"}),
        ("sessions", SESSION, {"token_hash": "h-2"}),
        ("tokens", TOKEN | {"interface": "a2a"}, {"token_hash": "h-2"}),
        ("client_requests", REQUEST | {"content_hash": "x"}, {"interface": "a2a"}),
        ("client_requests", REQUEST | {"content_hash": "x"}, {"request_key": "r-2"}),
        ("attempts", ATTEMPT | {"id": "a-2"}, {"id": "a-2", "attempt_number": 2}),
        ("attempts", ATTEMPT | {"id": "a-2"}, {"id": "a-2", "request_hash": "x"}),
        ("attempts", ATTEMPT | {"id": "a-2"}, {"id": "a-2", "purpose": "check"}),
        ("attempts", ATTEMPT | {"id": "a-2"}, {"id": "a-2", "turn": 2}),
        ("attempts", ATTEMPT | {"id": "a-2"}, {"id": "a-2", "revision": 1}),
        ("attempts", ATTEMPT | {"id": "a-2"}, {"id": "a-2", "output_try": 1}),
        ("attempts", ATTEMPT | {"id": "a-2"}, {"id": "a-2", "workflow_id": "case:run-2:case-1"}),
    ],
)
def test_unique_keys(
    people: sa.Engine, table: str, row: dict[str, object], allowed: dict[str, object]
) -> None:
    first = {
        "sessions": SESSION,
        "tokens": TOKEN,
        "client_requests": REQUEST,
        "attempts": ATTEMPT,
    }
    if table in first:  # the fixture has already saved the user
        insert(people, table, first[table])
    with pytest.raises(IntegrityError, match="UNIQUE"):
        insert(people, table, row)
    insert(people, table, row | allowed)
    assert len(rows(people, table)) == 2


def test_one_client_can_reuse_another_clients_request_key(people: sa.Engine) -> None:
    insert(people, "clients", CLIENT | {"id": "k-2"})
    insert(people, "client_requests", REQUEST, REQUEST | {"client_id": "k-2"})
    assert len(rows(people, "client_requests")) == 2


@pytest.mark.parametrize("state", ["queued", "investigating", "in_review", "decision_queued"])
def test_a_case_is_open_once_per_book(engine: sa.Engine, state: str) -> None:
    second = _second_case(engine, state)
    with pytest.raises(IntegrityError, match="UNIQUE"):
        insert(engine, "cases", second)
    with store.write_session(engine) as session:
        book = store.open_book(session, actor=OPERATOR)
    insert(engine, "cases", second | {"book_id": book})
    assert len(rows(engine, "cases")) == 2


@pytest.mark.parametrize("state", sorted(FINAL_STATES))
def test_a_finished_case_does_not_count_as_open(engine: sa.Engine, state: str) -> None:
    insert(engine, "cases", _second_case(engine, state))
    assert len(rows(engine, "cases")) == 2


def _second_case(engine: sa.Engine, first_state: str) -> dict[str, object]:
    """Put case-1 of run-1 in a state, and build an open row for the same case in run-2."""
    with store.write_session(engine) as session:
        start_run(session, "run-1", ["case-1"])
        start_run(session, "run-2", [])
    (row,) = rows(engine, "cases")
    with store.write_session(engine) as session:
        session.execute(sa.update(store.metadata.tables["cases"]).values(state=first_state))
    return row | {"run_id": "run-2", "state": "queued"}


def _second_ledger_row(engine: sa.Engine) -> dict[str, object]:
    """Post case-1, and build a ledger row for the same case in another run."""
    placed = place(engine, decision=APPROVE)
    finish(engine, placed.item_id)
    with store.write_session(engine) as session:
        start_run(session, "run-2", [])
    (row,) = rows(engine, "ledger")
    del row["id"]
    return row | {"run_id": "run-2"}


def test_the_ledger_has_one_row_for_each_book_and_case(engine: sa.Engine) -> None:
    second = _second_ledger_row(engine)
    with pytest.raises(IntegrityError, match="UNIQUE"):
        insert(engine, "ledger", second)
    with store.write_session(engine) as session:
        book = store.open_book(session, actor=OPERATOR)
    insert(engine, "ledger", second | {"book_id": book}, second | {"case_id": "case-2"})
    assert len(rows(engine, "ledger")) == 3


def test_the_ledger_key_can_be_dropped(engine: sa.Engine) -> None:
    """AC-5 also runs without it, to show that exactly-once does not depend on it."""
    second = _second_ledger_row(engine)
    with engine.begin() as connection:
        connection.exec_driver_sql("DROP INDEX uq_ledger_book_case")
    insert(engine, "ledger", second)
    assert len(rows(engine, "ledger")) == 2


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE audit SET actor = 'user:other'",
        "DELETE FROM audit",
        "INSERT OR REPLACE INTO audit (id, at, actor, action, target) "
        "SELECT id, at, 'user:other', action, target FROM audit",
    ],
    ids=["update", "delete", "replace"],
)
def test_the_audit_log_is_append_only(engine: sa.Engine, db_path: Path, statement: str) -> None:
    with store.write_session(engine) as session:
        store.write_audit(session, actor=APPROVER, action="test", target="x")
    before = dump(engine)["audit"]
    assert before
    outside = sqlite3.connect(db_path, isolation_level=None)  # without the engine's settings
    with pytest.raises(sqlite3.IntegrityError):
        outside.execute(statement)
    outside.close()
    assert dump(engine)["audit"] == before


def test_write_audit(engine: sa.Engine) -> None:
    earliest = int(time.time() * 1_000)
    actors = [APPROVER, "client:k-1", "system:worker", "agent:s2", "cli:local"]
    with store.write_session(engine) as session:
        for actor in actors:
            store.write_audit(
                session, actor=actor, action="user.create", target="u-1", detail={"role": "viewer"}
            )
    written = [row for row in rows(engine, "audit") if row["action"] == "user.create"]
    assert [row["actor"] for row in written] == actors
    for row in written:
        assert (row["target"], row["detail"]) == ("u-1", {"role": "viewer"})
        assert isinstance(row["at"], int)
        assert earliest <= row["at"] <= int(time.time() * 1_000)


@pytest.mark.parametrize("actor", ["", "ada", "user:", "robot:1", "cli:remote", "system"])
def test_write_audit_needs_a_known_kind_of_actor(engine: sa.Engine, actor: str) -> None:
    before = dump(engine)
    with pytest.raises(store.InvalidActor), store.write_session(engine) as session:
        store.write_audit(session, actor=actor, action="test", target="x")
    assert dump(engine) == before


def test_a_replacement_is_kept_beside_the_proposal(engine: sa.Engine) -> None:
    """AC-18: the ledger shows both."""
    placed = place(engine, decision=Decision(kind="replace", candidate_id="c-move"))
    assert finish(engine, placed.item_id) == "posted"
    (entry,) = rows(engine, "ledger")
    assert (entry["proposed_candidate_id"], entry["candidate_id"]) == ("c-low", "c-move")
    assert (entry["correction_type"], entry["amount_cents"]) == ("posted_to_wrong_booking", 2_500)
    assert (entry["counterparty"], entry["target_record_id"]) == ("booking", "booking-2")


def test_a_database_error_does_not_show_stored_values(engine: sa.Engine) -> None:
    """SQLAlchemy adds the parameters, such as password hashes, unless told not to."""
    user = {"username": "ada", "password_hash": "hash-in-a-row", "role": "viewer", "created_at": 1}
    insert = sa.insert(store.metadata.tables["users"])
    with store.write_session(engine) as session:
        session.execute(insert.values(id="user-1", **user))
    with pytest.raises(IntegrityError) as caught, store.write_session(engine) as session:
        session.execute(insert.values(id="user-2", **user))
    assert "users.username" in str(caught.value)
    assert "hash-in-a-row" not in str(caught.value) + repr(caught.value)
