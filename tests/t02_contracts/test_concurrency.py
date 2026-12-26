"""Races between threads, two writing processes, and DBOS datasource transactions."""

import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
import sqlalchemy as sa
from dbos import DBOS, SetWorkflowID, SQLAlchemyDatasource
from recon.domain import Decision
from recon.store import StateConflict, write_session
from t02_support import (
    APPROVE,
    APPROVER,
    LIMIT,
    OPERATOR,
    REJECT,
    WORKER,
    case_state,
    dump,
    finish,
    investigate,
    place,
    race,
    review,
    rows,
    start_run,
)

from recon import store

ROUNDS = 40
WRITES = 150


@pytest.fixture
def engines(db_path: Path) -> Iterator[tuple[sa.Engine, sa.Engine]]:
    """Two engines on one database, so that racing threads share no connection."""
    first, second = store.make_engine(db_path), store.make_engine(db_path)
    store.init_db(first)
    yield first, second
    first.dispose()
    second.dispose()


def queue(engine: sa.Engine, item_id: str, decision: Decision, actor: str = APPROVER) -> str:
    """Decide in its own transaction."""
    with write_session(engine) as session:
        store.queue_decision(session, review_item_id=item_id, decision=decision, actor=actor)
    return decision.kind


def cancel(engine: sa.Engine, case_id: str) -> str:
    """Cancel in its own transaction."""
    with write_session(engine) as session:
        store.cancel_case(session, run_id="run-1", case_id=case_id, actor=OPERATOR)
    return "cancel"


def cases_in_review(engine: sa.Engine) -> dict[str, str]:
    """One run with a case for each round, all in review. Gives the item of each case."""
    case_ids = [f"case-{number}" for number in range(ROUNDS)]
    with write_session(engine) as session:
        start_run(session, "run-1", case_ids)
        for case_id in case_ids:
            investigate(session, "run-1", case_id, amount_cents=100)
        return {case_id: review(session, "run-1", case_id) for case_id in case_ids}


def test_cancel_against_decide(engines: tuple[sa.Engine, sa.Engine]) -> None:
    """AC-38: exactly one wins, and a cancelled case never posts."""
    first, second = engines
    items = cases_in_review(first)
    decided: set[str] = set()
    for number, (case_id, item_id) in enumerate(items.items()):
        contenders = [
            lambda case_id=case_id: cancel(first, case_id),
            lambda item_id=item_id: queue(second, item_id, APPROVE),
        ]
        results = race(*(contenders if number % 2 else reversed(contenders)))
        winners = [result for result in results if isinstance(result, str)]
        (loser,) = [result for result in results if not isinstance(result, str)]
        assert len(winners) == 1
        assert isinstance(loser, StateConflict)
        if winners == ["approve"]:
            decided.add(case_id)
            assert loser.state == "decision_queued"
            assert finish(first, item_id) == "posted"
        else:
            assert loser.state == "cancelled"
            with pytest.raises(StateConflict):
                finish(first, item_id)
            assert case_state(first, "run-1", case_id) == "cancelled"
    assert {entry["case_id"] for entry in rows(first, "ledger")} == decided
    assert {row["review_item_id"] for row in rows(first, "decisions")} == {
        items[case_id] for case_id in decided
    }
    actions = [row["action"] for row in rows(first, "audit")]
    assert actions.count("case.decision_queued") == len(decided)
    assert actions.count("case.cancelled") == ROUNDS - len(decided)


def test_approve_against_reject(engines: tuple[sa.Engine, sa.Engine]) -> None:
    first, second = engines
    for item_id in cases_in_review(first).values():
        results = race(
            lambda item_id=item_id: queue(first, item_id, APPROVE, "user:ada"),
            lambda item_id=item_id: queue(second, item_id, REJECT, "user:sam"),
        )
        (winner,) = [result for result in results if isinstance(result, str)]
        (loser,) = [result for result in results if not isinstance(result, str)]
        assert isinstance(loser, StateConflict)
        (saved,) = [row for row in rows(first, "decisions") if row["review_item_id"] == item_id]
        assert saved["kind"] == winner
    assert len(rows(first, "decisions")) == ROUNDS


def test_two_runs_start_the_same_case(engines: tuple[sa.Engine, sa.Engine]) -> None:
    def start(engine: sa.Engine, run_id: str, case_id: str) -> store.RunStart:
        with write_session(engine) as session:
            return start_run(session, run_id, [case_id])

    first, second = engines
    for number in range(ROUNDS // 2):
        case_id = f"case-{number}"
        results = race(
            lambda case_id=case_id: start(first, f"a-{case_id}", case_id),
            lambda case_id=case_id: start(second, f"b-{case_id}", case_id),
        )
        started = [result for result in results if isinstance(result, store.RunStart)]
        assert sorted(len(result.queued) for result in started) == [0, 1]
        assert [result.skipped for result in started if not result.queued] == [{case_id: "open"}]
    assert len(rows(first, "cases")) == ROUNDS // 2


def test_two_postings_cannot_pass_the_limit_together(
    engines: tuple[sa.Engine, sa.Engine],
) -> None:
    first, second = engines
    for number in range(10):
        with write_session(first) as session:
            book = store.open_book(session, actor=OPERATOR)
        items = [
            place(
                first,
                case_id=f"case-{side}",
                run_id=f"run-{number}-{side}",
                amount_cents=600_000,
                decision=APPROVE,
            ).item_id
            for side in ("a", "b")
        ]
        results = race(
            lambda item_id=items[0]: finish(first, item_id),
            lambda item_id=items[1]: finish(second, item_id),
        )
        assert results.count("posted") == 1
        assert sum(isinstance(result, store.BookLimitExceeded) for result in results) == 1
        posted = [row["amount_cents"] for row in rows(first, "ledger") if row["book_id"] == book]
        assert posted == [600_000]


@pytest.mark.integration
def test_two_processes_lose_no_rows(engine: sa.Engine, db_path: Path) -> None:
    script = Path(__file__).with_name("t02_writer.py")
    with write_session(engine) as session:
        session.execute(
            sa.insert(store.metadata.tables["users"]).values(
                id="counter", username="counter", password_hash="-", role="viewer", created_at=1
            )
        )
    writers = {
        name: subprocess.Popen(
            [sys.executable, str(script), str(db_path), name, str(WRITES)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for name in ("one", "two")
    }
    try:
        for writer in writers.values():
            assert writer.stdout is not None
            if writer.stdout.readline() != "ready\n":
                pytest.fail(writer.communicate(timeout=30)[1])
        for writer in writers.values():
            assert writer.stdin is not None
            writer.stdin.write("go\n")
            writer.stdin.flush()
        for writer in writers.values():
            _, errors = writer.communicate(timeout=60)
            assert writer.returncode == 0, errors
    finally:
        for writer in writers.values():
            if writer.poll() is None:
                writer.kill()
                writer.communicate()
    targets = [row["target"] for row in rows(engine, "audit") if row["action"] == "test.write"]
    assert sorted(map(str, targets)) == sorted(
        f"{name}-{number}" for name in writers for number in range(WRITES)
    )
    (counter,) = rows(engine, "users")
    assert counter["failed_logins"] == 2 * WRITES


@pytest.fixture
def datasource(engine: sa.Engine, db_path: Path) -> Iterator[SQLAlchemyDatasource]:
    """DBOS datasource on the application database, with DBOS running."""
    system = db_path.with_name("dbos.sqlite")
    DBOS(
        config={
            "name": "t02-contracts",
            "system_database_url": f"sqlite:///{system.as_posix()}",
            "console_log_level": "ERROR",
        }
    )
    source = SQLAlchemyDatasource.create(f"sqlite:///{db_path.as_posix()}", engine=engine)
    yield source
    DBOS.destroy(destroy_registry=True)


@pytest.mark.integration
def test_posting_runs_in_a_dbos_transaction(
    engine: sa.Engine, datasource: SQLAlchemyDatasource
) -> None:
    placed = place(engine, decision=APPROVE)

    @DBOS.workflow()
    def decide(limit_cents: int, crash: bool) -> str:
        def post() -> str:
            state = store.finish_decision(
                datasource.sql_session(),
                review_item_id=placed.item_id,
                limit_cents=limit_cents,
                actor=WORKER,
            )
            if crash:
                raise RuntimeError("after the insert")
            return state

        return datasource.run_tx_step({"name": "post"}, post)

    DBOS.launch()
    before = dump(engine)
    with pytest.raises(RuntimeError, match="after the insert"), SetWorkflowID("crash"):
        decide(LIMIT, True)
    assert dump(engine) == before
    for _ in range(2):  # the second time DBOS replays the saved error
        with pytest.raises(store.BookLimitExceeded), SetWorkflowID("limit"):
            decide(0, False)
    assert dump(engine) == before
    for _ in range(2):
        with SetWorkflowID("post"):
            assert decide(LIMIT, False) == "posted"
    assert len(rows(engine, "ledger")) == 1


@pytest.mark.integration
def test_a_refusal_runs_in_a_dbos_transaction(
    engine: sa.Engine, datasource: SQLAlchemyDatasource
) -> None:
    """The void decision and the new review item commit together."""
    placed = place(engine, decision=APPROVE)

    def post_or_refuse() -> str:
        session = datasource.sql_session()
        try:
            return store.finish_decision(
                session, review_item_id=placed.item_id, limit_cents=0, actor=WORKER
            )
        except store.BookLimitExceeded:
            return store.void_decision(
                session, review_item_id=placed.item_id, reason="book_limit", actor=WORKER
            )

    new_id = datasource.run_tx_step(None, post_or_refuse)
    assert [row["status"] for row in rows(engine, "decisions")] == ["void"]
    links = {row["id"]: row["previous_item_id"] for row in rows(engine, "review_items")}
    assert links == {placed.item_id: None, new_id: placed.item_id}
    assert rows(engine, "ledger") == []
