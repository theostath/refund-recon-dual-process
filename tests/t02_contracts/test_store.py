"""Runs, state changes, decisions, posting and unfinished work."""

import pickle
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import get_args

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session
from t02_support import (
    APPROVE,
    APPROVER,
    LIMIT,
    OPERATOR,
    REJECT,
    WORKER,
    Placed,
    case_state,
    dump,
    finish,
    investigate,
    make_facts,
    make_proposal,
    make_snapshot,
    place,
    review,
    rows,
    start_run,
)

from recon import store
from recon.domain import (
    CaseState,
    CheckResult,
    Decision,
    Facts,
    Proposal,
    S1Result,
    case_workflow_id,
)
from recon.store import StateConflict, StoreError, write_session

STATES: tuple[CaseState, ...] = get_args(CaseState)


@dataclass(frozen=True)
class Change:
    """One way to change a case's state."""

    run: Callable[[Session, Placed], object]
    sources: frozenset[str]
    target: CaseState
    actor: str = WORKER
    decision: Decision | None = None
    item: bool = True


def _close(state: CaseState) -> Callable[[Session, Placed], object]:
    return lambda session, at: store.close_without_person(
        session,
        run_id=at.run_id,
        case_id=at.case_id,
        state=state,
        candidate_id="c-fee",
        actor=WORKER,
    )


def _finish(session: Session, at: Placed) -> object:
    return store.finish_decision(
        session, review_item_id=at.item_id, limit_cents=LIMIT, actor=WORKER
    )


CHANGES = {
    "start_investigating": Change(
        lambda session, at: store.start_investigating(
            session, run_id=at.run_id, case_id=at.case_id, actor=WORKER
        ),
        frozenset({"queued"}),
        "investigating",
        item=False,
    ),
    "close_match": Change(
        _close("closed_match"), frozenset({"investigating"}), "closed_match", item=False
    ),
    "close_no_correction": Change(
        _close("closed_no_correction"),
        frozenset({"investigating"}),
        "closed_no_correction",
        item=False,
    ),
    "send_to_review": Change(
        lambda session, at: review(session, at.run_id, at.case_id),
        frozenset({"investigating"}),
        "in_review",
        item=False,
    ),
    "cancel": Change(
        lambda session, at: store.cancel_case(
            session, run_id=at.run_id, case_id=at.case_id, actor=OPERATOR
        ),
        frozenset({"queued", "investigating", "in_review"}),
        "cancelled",
        actor=OPERATOR,
    ),
    "queue_decision": Change(
        lambda session, at: store.queue_decision(
            session, review_item_id=at.item_id, decision=APPROVE, actor=APPROVER
        ),
        frozenset({"in_review"}),
        "decision_queued",
        actor=APPROVER,
    ),
    "finish_approved": Change(_finish, frozenset({"decision_queued"}), "posted", decision=APPROVE),
    "finish_rejected": Change(
        _finish, frozenset({"decision_queued"}), "closed_rejected", decision=REJECT
    ),
    "finish_no_action": Change(
        _finish,
        frozenset({"decision_queued"}),
        "closed_no_correction",
        decision=Decision(kind="replace", candidate_id="c-fee"),
    ),
    "void": Change(
        lambda session, at: store.void_decision(
            session, review_item_id=at.item_id, reason="permission", actor=WORKER
        ),
        frozenset({"decision_queued"}),
        "in_review",
        decision=APPROVE,
    ),
}
ALLOWED = [(name, state) for name in CHANGES for state in STATES if state in CHANGES[name].sources]
FORBIDDEN = [
    (name, state) for name in CHANGES for state in STATES if state not in CHANGES[name].sources
]
# Every table that a change inserts into, so that each insert can be made to fail.
WRITES = [(name, "audit") for name in CHANGES] + [
    ("send_to_review", "review_items"),
    ("queue_decision", "decisions"),
    ("finish_approved", "ledger"),
    ("void", "review_items"),
]


def place_for(engine: sa.Engine, change: Change, state: str) -> Placed:
    """Prepare a real case for a change, then force its state."""
    if change.item:
        placed = place(engine, decision=change.decision)
    else:
        with write_session(engine) as session:
            start_run(session, "run-1", ["case-1"])
            investigate(session, "run-1", "case-1")
        placed = Placed("run-1", "case-1", "")
    with write_session(engine) as session:
        session.execute(sa.update(store.metadata.tables["cases"]).values(state=state))
    return placed


@pytest.mark.parametrize(("name", "state"), ALLOWED)
def test_allowed_change(engine: sa.Engine, name: str, state: str) -> None:
    change = CHANGES[name]
    placed = place_for(engine, change, state)
    earlier = len(rows(engine, "audit"))
    statements: list[str] = []

    def record(*details: object) -> None:
        statements.append(str(details[2]))

    sa.event.listen(engine, "before_cursor_execute", record)
    with write_session(engine) as session:
        change.run(session, placed)
    sa.event.remove(engine, "before_cursor_execute", record)

    assert case_state(engine, "run-1", "case-1") == change.target
    (entry,) = rows(engine, "audit")[earlier:]
    assert (entry["actor"], entry["action"], entry["target"]) == (
        change.actor,
        f"case.{change.target}",
        case_workflow_id("run-1", "case-1"),
    )
    updates = [text.partition("WHERE") for text in statements if re.match(r"\s*UPDATE\b", text)]
    conditions = [where for changed, _, where in updates if re.search(r"\bstate\W*=", changed)]
    assert len(conditions) == 1
    assert re.search(r"\bstate\b", conditions[0])


@pytest.mark.parametrize(("name", "state"), FORBIDDEN)
def test_forbidden_change_writes_nothing(engine: sa.Engine, name: str, state: str) -> None:
    placed = place_for(engine, CHANGES[name], state)
    before = dump(engine)
    # The error is caught inside the transaction, so anything written before it would be saved.
    with write_session(engine) as session, pytest.raises(StateConflict) as caught:
        CHANGES[name].run(session, placed)
    assert caught.value.state == state
    assert dump(engine) == before


@pytest.mark.parametrize(("name", "table"), WRITES)
def test_a_failed_part_undoes_the_whole_change(engine: sa.Engine, name: str, table: str) -> None:
    change = CHANGES[name]
    placed = place_for(engine, change, min(change.sources))
    with engine.begin() as connection:
        connection.exec_driver_sql(
            f"CREATE TRIGGER fail_insert BEFORE INSERT ON {table} "
            "BEGIN SELECT RAISE(ABORT, 'planted failure'); END"
        )
    before = dump(engine)
    with pytest.raises(DBAPIError, match="planted failure"), write_session(engine) as session:
        change.run(session, placed)
    assert dump(engine) == before


@pytest.mark.parametrize("name", CHANGES)
def test_the_caller_owns_the_transaction(engine: sa.Engine, name: str) -> None:
    """A store function that commits would split a posting from its DBOS checkpoint."""
    change = CHANGES[name]
    placed = place_for(engine, change, min(change.sources))
    before = dump(engine)
    with pytest.raises(RuntimeError, match="caller"), write_session(engine) as session:
        change.run(session, placed)
        raise RuntimeError("caller")
    assert dump(engine) == before


# Runs and books


def test_create_run_saves_the_run_and_its_cases(engine: sa.Engine) -> None:
    with write_session(engine) as session:
        book = store.current_book(session)
        started = store.create_run(
            session,
            run_id="run-1",
            kind="full",
            started_by=OPERATOR,
            snapshot=make_snapshot(),
            case_ids=["case-1", "case-2"],
        )
    assert (started.run_id, started.book_id) == ("run-1", book)
    assert sorted(started.queued) == ["case-1", "case-2"]
    assert started.skipped == {}
    (run,) = rows(engine, "runs")
    assert (run["id"], run["book_id"], run["kind"]) == ("run-1", book, "full")
    assert (run["started_by"], run["client_id"]) == (OPERATOR, None)
    cases = rows(engine, "cases")
    assert {(case["case_id"], case["state"], case["book_id"]) for case in cases} == {
        ("case-1", "queued", book),
        ("case-2", "queued", book),
    }
    (entry,) = [row for row in rows(engine, "audit") if row["action"] == "run.start"]
    assert (entry["actor"], entry["target"]) == (OPERATOR, "run-1")


@pytest.mark.parametrize("table", ["runs", "cases", "audit"])
def test_a_failed_start_saves_nothing(engine: sa.Engine, table: str) -> None:
    before = dump(engine)
    with engine.begin() as connection:
        connection.exec_driver_sql(
            f"CREATE TRIGGER fail_insert BEFORE INSERT ON {table} "
            "BEGIN SELECT RAISE(ABORT, 'planted failure'); END"
        )
    with pytest.raises(DBAPIError, match="planted failure"), write_session(engine) as session:
        start_run(session, "run-1", ["case-1"])
    assert dump(engine) == before


def test_a_run_id_is_used_once(engine: sa.Engine) -> None:
    with write_session(engine) as session:
        start_run(session, "run-1", ["case-1"])
    before = dump(engine)
    with pytest.raises(store.RunExists), write_session(engine) as session:
        start_run(session, "run-1", ["case-2"])
    assert dump(engine) == before


def test_a_run_skips_open_and_posted_cases_and_says_so(engine: sa.Engine) -> None:
    posted = place(engine, case_id="case-posted", run_id="run-a", decision=APPROVE)
    finish(engine, posted.item_id)
    rejected = place(engine, case_id="case-rejected", run_id="run-b", decision=REJECT)
    finish(engine, rejected.item_id)
    place(engine, case_id="case-open", run_id="run-c")
    with write_session(engine) as session:
        started = start_run(
            session, "run-2", ["case-posted", "case-rejected", "case-open", "case-new"]
        )
    assert sorted(started.queued) == ["case-new", "case-rejected"]
    assert started.skipped == {"case-posted": "posted", "case-open": "open"}
    saved = {case["case_id"] for case in rows(engine, "cases") if case["run_id"] == "run-2"}
    assert saved == {"case-new", "case-rejected"}


@pytest.mark.parametrize("why", ["open", "posted"])
def test_an_outside_investigation_of_an_unavailable_case_is_refused(
    engine: sa.Engine, why: str
) -> None:
    placed = place(engine, decision=APPROVE)
    if why == "posted":
        finish(engine, placed.item_id)
    before = dump(engine)
    with pytest.raises(store.CaseUnavailable) as caught, write_session(engine) as session:
        store.create_run(
            session,
            run_id="run-2",
            kind="outside",
            started_by="client:k-1",
            snapshot=make_snapshot(),
            case_ids=["case-1"],
            on_unavailable="refuse",
        )
    assert (caught.value.case_id, caught.value.why) == ("case-1", why)
    assert dump(engine) == before


def test_a_new_book_makes_every_case_available(engine: sa.Engine) -> None:
    finish(engine, place(engine, decision=APPROVE).item_id)
    with write_session(engine) as session:
        old = store.current_book(session)
        new = store.open_book(session, actor=OPERATOR)
        assert new != old
        assert store.current_book(session) == new
        started = start_run(session, "run-2", ["case-1"])
    assert (started.book_id, started.queued) == (new, ("case-1",))
    (entry,) = [row for row in rows(engine, "audit") if row["action"] == "book.open"]
    assert entry["actor"] == OPERATOR


def test_a_run_can_name_its_book(engine: sa.Engine) -> None:
    with write_session(engine) as session:
        old = store.current_book(session)
        store.open_book(session, actor=OPERATOR)
        started = store.create_run(
            session,
            run_id="run-1",
            kind="evaluation",
            started_by="cli:local",
            snapshot=make_snapshot(),
            case_ids=["case-1"],
            book_id=old,
        )
    assert started.book_id == old
    assert [case["book_id"] for case in rows(engine, "cases")] == [old]


def test_a_saved_run_keeps_its_settings(
    engine: sa.Engine, db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC-21: a threshold changed between kill and restart affects only later runs."""
    monkeypatch.setenv("THRESHOLDS__CONFIDENCE", "0.6")
    first = make_snapshot()
    with write_session(engine) as session:
        start_run(session, "run-1", ["case-1"])
    engine.dispose()
    monkeypatch.setenv("THRESHOLDS__CONFIDENCE", "0.9")
    restarted = store.make_engine(db_path)
    store.init_db(restarted)
    with write_session(restarted) as session:
        start_run(session, "run-2", ["case-2"])
    with store.read_session(restarted) as session:
        assert store.load_snapshot(session, run_id="run-1") == first
        assert store.load_snapshot(session, run_id="run-1").thresholds.confidence == 0.6
        assert store.load_snapshot(session, run_id="run-2").thresholds.confidence == 0.9
    restarted.dispose()


# Findings, closing and review


def test_findings_are_saved_piece_by_piece(engine: sa.Engine) -> None:
    s1 = S1Result(
        order_a={"c-low": 1.0},
        order_b={"c-low": 1.0},
        confidence_a=1.0,
        confidence_b=1.0,
        notes_contradict=0.0,
        suspected_instruction=0.0,
        enough_evidence=1.0,
    )
    check = CheckResult(status="passed", failed_claims=(), supports_candidate=True)
    with write_session(engine) as session:
        start_run(session, "run-1", ["case-1", "case-2"])
        for case_id in ("case-1", "case-2"):
            store.start_investigating(session, run_id="run-1", case_id=case_id, actor=WORKER)
        store.save_findings(session, run_id="run-1", case_id="case-1", facts=make_facts())
        store.save_findings(
            session, run_id="run-1", case_id="case-1", s1=s1, reasons=["high_value"]
        )
        store.save_findings(
            session, run_id="run-1", case_id="case-1", proposal=make_proposal(), check=check
        )
    found = {str(case["case_id"]): case for case in rows(engine, "cases")}
    case = found["case-1"]
    assert Facts.model_validate(case["facts"]) == make_facts()
    assert S1Result.model_validate(case["s1_result"]) == s1
    assert case["reasons"] == ["high_value"]
    assert Proposal.model_validate(case["proposal"]) == make_proposal()
    assert CheckResult.model_validate(case["check_result"]) == check
    assert found["case-2"]["facts"] is None


@pytest.mark.parametrize("state", [state for state in STATES if state != "investigating"])
def test_findings_need_a_case_under_investigation(engine: sa.Engine, state: str) -> None:
    """A cancelled workflow stops without writing a result."""
    placed = place_for(engine, CHANGES["start_investigating"], state)
    before = dump(engine)
    with pytest.raises(StateConflict) as caught, write_session(engine) as session:
        store.save_findings(
            session, run_id=placed.run_id, case_id=placed.case_id, reasons=["high_value"]
        )
    assert caught.value.state == state
    assert dump(engine) == before


@pytest.mark.parametrize("state", ["closed_match", "closed_no_correction"])
def test_closing_without_a_person_is_marked(engine: sa.Engine, state: CaseState) -> None:
    placed = place_for(engine, CHANGES["close_match"], "investigating")
    with write_session(engine) as session:
        _close(state)(session, placed)
    (case,) = rows(engine, "cases")
    assert (case["closed_without_person"], case["final_candidate_id"]) == (True, "c-fee")
    assert rows(engine, "ledger") == []


@pytest.mark.parametrize("state", ["posted", "closed_rejected", "cancelled", "in_review"])
def test_closing_without_a_person_cannot_reach_other_states(
    engine: sa.Engine, state: CaseState
) -> None:
    placed = place_for(engine, CHANGES["close_match"], "investigating")
    before = dump(engine)
    with pytest.raises(ValueError, match=state), write_session(engine) as session:
        _close(state)(session, placed)
    assert dump(engine) == before


def test_a_review_item_holds_the_proposal(engine: sa.Engine) -> None:
    placed = place(engine)
    (item,) = rows(engine, "review_items")
    assert (item["id"], item["run_id"], item["case_id"]) == (placed.item_id, "run-1", "case-1")
    assert (item["status"], item["cause"], item["reasons"]) == (
        "open",
        "proposal",
        ["low_confidence"],
    )
    assert (item["proposed_candidate_id"], item["previous_item_id"]) == ("c-low", None)
    assert Proposal.model_validate(item["proposal"]) == make_proposal()


def test_a_case_without_a_proposal_can_be_reviewed(engine: sa.Engine) -> None:
    placed = place(engine, proposed=None)
    (item,) = rows(engine, "review_items")
    assert (item["proposed_candidate_id"], item["proposal"]) == (None, None)
    with write_session(engine) as session:
        store.queue_decision(
            session,
            review_item_id=placed.item_id,
            decision=Decision(kind="replace", candidate_id="c-low"),
            actor=APPROVER,
        )
    assert finish(engine, placed.item_id) == "posted"
    (entry,) = rows(engine, "ledger")
    assert (entry["proposed_candidate_id"], entry["candidate_id"]) == (None, "c-low")


def test_cancelling_closes_the_item_and_keeps_the_reasons(engine: sa.Engine) -> None:
    """A flagged case that is cancelled stays visible to senior approvers."""
    placed = place(engine)
    with write_session(engine) as session:
        store.cancel_case(session, run_id="run-1", case_id="case-1", actor=OPERATOR)
    (item,), (case,) = rows(engine, "review_items"), rows(engine, "cases")
    assert (item["status"], item["reasons"]) == ("cancelled", ["low_confidence"])
    assert case["reasons"] == ["low_confidence"]
    with pytest.raises(StateConflict) as caught, write_session(engine) as session:
        store.queue_decision(
            session, review_item_id=placed.item_id, decision=APPROVE, actor=APPROVER
        )
    assert caught.value.state == "cancelled"


# Decisions and posting


def test_a_decision_is_recorded_with_its_person(engine: sa.Engine) -> None:
    placed = place(engine, decision=Decision(kind="replace", candidate_id="c-move"))
    (decision,), (item,) = rows(engine, "decisions"), rows(engine, "review_items")
    assert (decision["review_item_id"], decision["decided_by"]) == (placed.item_id, APPROVER)
    assert (decision["kind"], decision["candidate_id"]) == ("replace", "c-move")
    assert (decision["status"], decision["finished_at"]) == ("queued", None)
    assert item["status"] == "decided"


def test_a_second_decision_is_a_conflict(engine: sa.Engine) -> None:
    """AC-7: approve then reject gives one outcome."""
    placed = place(engine, decision=APPROVE)
    before = dump(engine)
    with pytest.raises(StateConflict) as caught, write_session(engine) as session:
        store.queue_decision(
            session, review_item_id=placed.item_id, decision=REJECT, actor="user:sam"
        )
    assert caught.value.state == "decision_queued"
    assert dump(engine) == before


@pytest.mark.parametrize(
    "actor", ["agent:s2", "client:k-1", "system:worker", "cli:local", "user:", "ada"]
)
def test_only_a_person_decides(engine: sa.Engine, actor: str) -> None:
    placed = place(engine)
    before = dump(engine)
    with pytest.raises(store.InvalidActor), write_session(engine) as session:
        store.queue_decision(session, review_item_id=placed.item_id, decision=APPROVE, actor=actor)
    assert dump(engine) == before


def test_an_agent_cannot_post(engine: sa.Engine) -> None:
    placed = place(engine, decision=APPROVE)
    before = dump(engine)
    with pytest.raises(store.InvalidActor), write_session(engine) as session:
        store.finish_decision(
            session, review_item_id=placed.item_id, limit_cents=LIMIT, actor="agent:s2"
        )
    assert dump(engine) == before


@pytest.mark.parametrize(
    ("proposed", "decision"),
    [
        (None, APPROVE),
        ("c-invented", APPROVE),
        ("c-low", Decision(kind="replace", candidate_id="c-invented")),
    ],
    ids=["nothing-proposed", "unlisted-proposal", "unlisted-replacement"],
)
def test_only_a_listed_candidate_can_be_chosen(
    engine: sa.Engine, proposed: str | None, decision: Decision
) -> None:
    placed = place(engine, proposed=proposed)
    before = dump(engine)
    with pytest.raises(store.InvalidDecision), write_session(engine) as session:
        store.queue_decision(
            session, review_item_id=placed.item_id, decision=decision, actor=APPROVER
        )
    assert dump(engine) == before


def test_posting_writes_the_ledger(engine: sa.Engine) -> None:
    placed = place(engine, decision=APPROVE)
    assert finish(engine, placed.item_id) == "posted"
    (entry,) = rows(engine, "ledger")
    (case,), (decision,) = rows(engine, "cases"), rows(engine, "decisions")
    assert (entry["book_id"], entry["case_id"], entry["run_id"]) == (
        case["book_id"],
        "case-1",
        "run-1",
    )
    assert (entry["review_item_id"], entry["decided_by"]) == (placed.item_id, APPROVER)
    assert (entry["candidate_id"], entry["proposed_candidate_id"]) == ("c-low", "c-low")
    assert (entry["correction_type"], entry["amount_cents"]) == ("refund_too_low", 4_000)
    assert (entry["counterparty"], entry["target_record_id"]) == ("customer", None)
    assert (case["final_candidate_id"], case["closed_without_person"]) == ("c-low", False)
    assert decision["status"] == "done"
    assert decision["finished_at"] is not None


@pytest.mark.parametrize(
    ("decision", "state", "candidate"),
    [
        (REJECT, "closed_rejected", None),
        (Decision(kind="replace", candidate_id="c-fee"), "closed_no_correction", "c-fee"),
        (Decision(kind="replace", candidate_id="c-none"), "closed_no_correction", "c-none"),
    ],
    ids=["reject", "no-action", "insufficient-evidence"],
)
def test_other_outcomes_write_no_ledger_row(
    engine: sa.Engine, decision: Decision, state: str, candidate: str | None
) -> None:
    placed = place(engine, decision=decision)
    assert finish(engine, placed.item_id, limit_cents=0) == state
    (case,), (saved,) = rows(engine, "cases"), rows(engine, "decisions")
    assert (case["state"], case["final_candidate_id"]) == (state, candidate)
    assert saved["status"] == "done"
    assert rows(engine, "ledger") == []


def test_a_case_already_in_the_ledger_is_not_posted_again(engine: sa.Engine) -> None:
    first = place(engine, case_id="case-1", run_id="run-1", decision=APPROVE)
    second = place(engine, case_id="case-2", run_id="run-2", decision=APPROVE)
    finish(engine, first.item_id)
    (entry,) = rows(engine, "ledger")
    del entry["id"]
    ledger = store.metadata.tables["ledger"]
    with write_session(engine) as session:
        session.execute(sa.insert(ledger).values(**entry | {"case_id": "case-2"}))
    # The limit is full too: an amount that is already there must not count again.
    assert finish(engine, second.item_id, limit_cents=8_000) == "already_posted"
    assert case_state(engine, "run-2", "case-2") == "already_posted"
    assert len(rows(engine, "ledger")) == 2


def test_the_book_limit_is_checked_at_the_limit_and_one_past_it(engine: sa.Engine) -> None:
    first = place(engine, case_id="case-1", run_id="run-1", decision=APPROVE)
    second = place(engine, case_id="case-2", run_id="run-2", decision=APPROVE)
    assert finish(engine, first.item_id, limit_cents=4_000) == "posted"
    before = dump(engine)
    with pytest.raises(store.BookLimitExceeded):
        finish(engine, second.item_id, limit_cents=7_999)
    assert dump(engine) == before
    assert finish(engine, second.item_id, limit_cents=8_000) == "posted"


def test_the_limit_belongs_to_one_book(engine: sa.Engine) -> None:
    finish(engine, place(engine, decision=APPROVE).item_id, limit_cents=4_000)
    with write_session(engine) as session:
        store.open_book(session, actor=OPERATOR)
    second = place(engine, run_id="run-2", decision=APPROVE)
    assert finish(engine, second.item_id, limit_cents=4_000) == "posted"


def test_a_refused_posting_opens_a_linked_item(engine: sa.Engine) -> None:
    """The refusal and the new item are one transaction."""
    placed = place(engine, decision=APPROVE)
    with write_session(engine) as session:
        with pytest.raises(store.BookLimitExceeded):
            store.finish_decision(
                session, review_item_id=placed.item_id, limit_cents=3_999, actor=WORKER
            )
        new_id = store.void_decision(
            session, review_item_id=placed.item_id, reason="book_limit", actor=WORKER
        )
    assert new_id != placed.item_id
    (decision,) = rows(engine, "decisions")
    assert (decision["status"], decision["void_reason"]) == ("void", "book_limit")
    items = {str(item["id"]): item for item in rows(engine, "review_items")}
    old, new = items[placed.item_id], items[new_id]
    assert len(items) == 2
    assert old["status"] == "decided"
    assert (new["status"], new["previous_item_id"], new["cause"]) == (
        "open",
        placed.item_id,
        "book_limit",
    )
    for column in ("run_id", "case_id", "proposed_candidate_id", "proposal", "reasons"):
        assert new[column] == old[column]
    assert case_state(engine, "run-1", "case-1") == "in_review"
    assert rows(engine, "ledger") == []


def test_only_the_newest_item_counts_after_a_void(engine: sa.Engine) -> None:
    placed = place(engine, decision=APPROVE)
    with write_session(engine) as session:
        new_id = store.void_decision(
            session, review_item_id=placed.item_id, reason="permission", actor=WORKER
        )
    with pytest.raises(StateConflict), write_session(engine) as session:
        store.queue_decision(
            session, review_item_id=placed.item_id, decision=APPROVE, actor=APPROVER
        )
    with write_session(engine) as session:
        store.queue_decision(session, review_item_id=new_id, decision=APPROVE, actor="user:sam")
    before = dump(engine)
    with pytest.raises(StateConflict):  # a late workflow of the void decision
        finish(engine, placed.item_id)
    with pytest.raises(StateConflict), write_session(engine) as session:
        store.void_decision(session, review_item_id=placed.item_id, reason="late", actor=WORKER)
    assert dump(engine) == before
    assert finish(engine, new_id) == "posted"
    assert [entry["decided_by"] for entry in rows(engine, "ledger")] == ["user:sam"]


# Work that DBOS does not have yet


def test_starts_without_a_workflow(engine: sa.Engine) -> None:
    with write_session(engine) as session:
        start_run(session, "run-1", ["case-1", "case-2", "case-3", "case-4"])
        store.mark_start_queued(session, run_id="run-1", case_id="case-1")
        store.mark_start_queued(session, run_id="run-1", case_id="case-1")
        store.cancel_case(session, run_id="run-1", case_id="case-2", actor=OPERATOR)
        store.start_investigating(session, run_id="run-1", case_id="case-3", actor=WORKER)
    with store.read_session(engine) as session:
        assert [tuple(key) for key in store.starts_without_workflow(session)] == [
            ("run-1", "case-4")
        ]
        assert store.decisions_without_workflow(session) == []


def test_decisions_without_a_workflow(engine: sa.Engine) -> None:
    waiting = place(engine, case_id="case-1", run_id="run-1", decision=APPROVE)
    marked = place(engine, case_id="case-2", run_id="run-2", decision=REJECT)
    done = place(engine, case_id="case-3", run_id="run-3", decision=REJECT)
    void = place(engine, case_id="case-4", run_id="run-4", decision=APPROVE)
    place(engine, case_id="case-5", run_id="run-5")
    finish(engine, done.item_id)
    with write_session(engine) as session:
        store.mark_decision_queued(session, review_item_id=marked.item_id)
        store.mark_decision_queued(session, review_item_id=marked.item_id)
        store.void_decision(session, review_item_id=void.item_id, reason="x", actor=WORKER)
    with store.read_session(engine) as session:
        assert store.decisions_without_workflow(session) == [waiting.item_id]


# Errors


def test_unknown_ids_are_not_found(engine: sa.Engine) -> None:
    calls: list[Callable[[Session], object]] = [
        lambda session: store.load_snapshot(session, run_id="none"),
        lambda session: store.start_investigating(
            session, run_id="none", case_id="case-1", actor=WORKER
        ),
        lambda session: store.cancel_case(session, run_id="run-1", case_id="none", actor=OPERATOR),
        lambda session: store.queue_decision(
            session, review_item_id="none", decision=REJECT, actor=APPROVER
        ),
        lambda session: store.finish_decision(
            session, review_item_id="none", limit_cents=LIMIT, actor=WORKER
        ),
        lambda session: store.void_decision(
            session, review_item_id="none", reason="x", actor=WORKER
        ),
    ]
    place(engine)
    before = dump(engine)
    for call in calls:
        with pytest.raises(store.NotFound), write_session(engine) as session:
            call(session)
    assert dump(engine) == before


def test_errors_survive_pickling(engine: sa.Engine) -> None:
    """DBOS saves a step's error with pickle and raises it again on replay."""
    placed = place(engine)
    with pytest.raises(StateConflict) as conflict:
        finish(engine, placed.item_id)
    copy = pickle.loads(pickle.dumps(conflict.value))  # noqa: S301 - our own bytes
    assert type(copy) is StateConflict
    assert copy.state == "in_review"
    assert str(copy) == str(conflict.value)
    with pytest.raises(store.CaseUnavailable) as unavailable, write_session(engine) as session:
        store.create_run(
            session,
            run_id="run-2",
            kind="outside",
            started_by="client:k-1",
            snapshot=make_snapshot(),
            case_ids=["case-1"],
            on_unavailable="refuse",
        )
    other = pickle.loads(pickle.dumps(unavailable.value))  # noqa: S301 - our own bytes
    assert (type(other), other.case_id, other.why) == (store.CaseUnavailable, "case-1", "open")


def test_errors_share_a_base() -> None:
    for error in (
        StateConflict,
        store.NotFound,
        store.RunExists,
        store.CaseUnavailable,
        store.InvalidDecision,
        store.InvalidActor,
        store.BookLimitExceeded,
    ):
        assert issubclass(error, StoreError)
