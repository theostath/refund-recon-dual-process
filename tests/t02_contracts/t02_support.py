"""Shared builders for the store tests. Everything goes through the public store functions."""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from threading import Barrier

import sqlalchemy as sa
from recon.config import RunSnapshot, Settings
from recon.domain import Candidate, CaseState, Decision, Facts, Proposal, RecordExists
from sqlalchemy.orm import Session

from recon import store

OPERATOR = "user:olivia"
APPROVER = "user:ada"
WORKER = "system:worker"
LIMIT = 1_000_000

APPROVE = Decision(kind="approve")
REJECT = Decision(kind="reject")


def make_snapshot() -> RunSnapshot:
    """Snapshot of the default settings."""
    return Settings().snapshot()


def make_facts(case_id: str = "case-1", amount_cents: int = 4_000) -> Facts:
    """Facts with a correction, a second correction, a no-action candidate and the fallback."""
    return Facts(
        case_id=case_id,
        differences={"refund": -amount_cents},
        day_counts={"refund_to_settlement": 12},
        candidates=(
            Candidate(
                id="c-low",
                type="refund_too_low",
                record_ids=("refund-1",),
                amount_cents=amount_cents,
                counterparty="customer",
            ),
            Candidate(
                id="c-move",
                type="posted_to_wrong_booking",
                record_ids=("refund-1",),
                amount_cents=2_500,
                counterparty="booking",
                target_record_id="booking-2",
            ),
            Candidate(
                id="c-fee",
                type="fee_retained_correctly",
                record_ids=("refund-1", "fare-1"),
                amount_cents=0,
                counterparty=None,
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
        supported_no_action=frozenset({"c-fee"}),
    )


def make_proposal(candidate_id: str = "c-low") -> Proposal:
    """Proposal with one claim."""
    return Proposal(
        candidate_id=candidate_id,
        claims=(RecordExists(record_id="refund-1"),),
        explanation="The refund is short.",
    )


def start_run(session: Session, run_id: str, case_ids: list[str]) -> store.RunStart:
    """Create a full run with default settings."""
    return store.create_run(
        session,
        run_id=run_id,
        kind="full",
        started_by=OPERATOR,
        snapshot=make_snapshot(),
        case_ids=case_ids,
    )


def investigate(session: Session, run_id: str, case_id: str, amount_cents: int = 4_000) -> None:
    """Move a queued case to `investigating` and save its facts."""
    store.start_investigating(session, run_id=run_id, case_id=case_id, actor=WORKER)
    store.save_findings(
        session,
        run_id=run_id,
        case_id=case_id,
        facts=make_facts(case_id, amount_cents),
        reasons=["low_confidence"],
        proposal=make_proposal(),
    )


def review(session: Session, run_id: str, case_id: str, proposed: str | None = "c-low") -> str:
    """Open the review item of a case under investigation."""
    return store.send_to_review(
        session,
        run_id=run_id,
        case_id=case_id,
        cause="proposal",
        reasons=["low_confidence"],
        proposed_candidate_id=proposed,
        proposal=make_proposal(proposed) if proposed else None,
        actor=WORKER,
    )


@dataclass(frozen=True)
class Placed:
    """A case and its review item."""

    run_id: str
    case_id: str
    item_id: str


def place(
    engine: sa.Engine,
    *,
    case_id: str = "case-1",
    run_id: str = "run-1",
    amount_cents: int = 4_000,
    proposed: str | None = "c-low",
    decision: Decision | None = None,
) -> Placed:
    """Bring a case to `in_review`, or to `decision_queued` if a decision is given."""
    with store.write_session(engine) as session:
        start_run(session, run_id, [case_id])
        investigate(session, run_id, case_id, amount_cents)
        item_id = review(session, run_id, case_id, proposed)
        if decision is not None:
            store.queue_decision(session, review_item_id=item_id, decision=decision, actor=APPROVER)
    return Placed(run_id, case_id, item_id)


def finish(engine: sa.Engine, item_id: str, limit_cents: int = LIMIT) -> CaseState:
    """Finish a decision in its own transaction."""
    with store.write_session(engine) as session:
        return store.finish_decision(
            session, review_item_id=item_id, limit_cents=limit_cents, actor=WORKER
        )


def rows(engine: sa.Engine, table: str) -> list[dict[str, object]]:
    """All rows of a table."""
    with engine.connect() as connection:
        found = connection.execute(sa.select(store.metadata.tables[table]))
        return [dict(row) for row in found.mappings()]


def dump(engine: sa.Engine) -> dict[str, list[str]]:
    """The whole database, in a form that can be compared."""
    return {name: sorted(map(repr, rows(engine, name))) for name in store.metadata.tables}


def case_state(engine: sa.Engine, run_id: str, case_id: str) -> object:
    """Current state of one case."""
    (state,) = (
        row["state"]
        for row in rows(engine, "cases")
        if row["run_id"] == run_id and row["case_id"] == case_id
    )
    return state


def race[T](*contenders: Callable[[], T]) -> list[T | store.StoreError]:
    """Run functions in threads released together. Only the store's own errors count as losing."""
    barrier = Barrier(len(contenders), timeout=30)

    def run(contender: Callable[[], T]) -> T | store.StoreError:
        barrier.wait()
        try:
            return contender()
        except store.StoreError as error:
            return error

    with ThreadPoolExecutor(len(contenders)) as pool:
        return list(pool.map(run, contenders))
