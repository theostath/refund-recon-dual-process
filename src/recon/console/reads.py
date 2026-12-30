"""What the console shows, read from the databases (`tests/t12_console/INTERFACE.md`).

Each public function that takes an actor checks its permission in the caller's read transaction.
"""

import logging
import threading
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict
from typing import Any

import sqlalchemy as sa
from dbos import DBOSClient
from sqlalchemy.orm import Session

from recon import store
from recon.audit import read_audit
from recon.config import RunSnapshot, Settings
from recon.demo_report import problem_text
from recon.domain import Facts, S1Result, case_workflow_id, decision_workflow_id
from recon.facts import RefundCase
from recon.permissions import PermissionDenied, require, require_decision
from recon.privacy import restore
from recon.router import first_choice
from recon.workflows import APPLICATION, dbos_url

Json = dict[str, Any]
Condition = sa.ColumnElement[bool]

_NEWEST_RUNS = 100
_ATTEMPT_FIELDS = (
    "id",
    "purpose",
    "turn",
    "revision",
    "output_try",
    "attempt_number",
    "process_id",
    "mode",
    "status",
    "provider",
    "model",
    "served_model",
    "served_provider",
    "input_tokens",
    "output_tokens",
    "reserve_nusd",
    "cost_nusd",
    "error",
    "started_at",
    "finished_at",
)
_GUARDRAIL_FIELDS = ("place", "rule", "action", "detail", "created_at")

_log = logging.getLogger(__name__)


# Parts


def _names(session: Session, actors: Iterable[str]) -> dict[str, str]:
    """The names of the people and clients among these actors."""
    ids: dict[str, set[str]] = defaultdict(set)
    for actor in actors:
        kind, _, actor_id = actor.partition(":")
        ids[kind].add(actor_id)
    found = {}
    for kind, key, name in (
        ("user", store.users.c.id, store.users.c.username),
        ("client", store.clients.c.id, store.clients.c.name),
    ):
        for row in session.execute(sa.select(key, name).where(key.in_(ids[kind]))):
            found[f"{kind}:{row[0]}"] = str(row[1])
    return found


def _actor(names: Mapping[str, str], actor: str) -> Json:
    """An actor with its name, if it has one."""
    return {"id": actor, "name": names.get(actor)}


def _costs() -> tuple[sa.Label[Any], ...]:
    """How many attempts there are, what is known of their cost, and how many have none."""
    cost = store.attempts.c.cost_nusd
    return (
        sa.func.count().label("attempts"),
        sa.func.coalesce(sa.func.sum(cost), 0).label("cost_nusd"),
        (sa.func.count() - sa.func.count(cost)).label("unknown_costs"),
    )


def _choices(snapshot: RunSnapshot) -> Json:
    """The settings of a run that a person can choose."""
    system2 = snapshot.system2
    return {"model": system2.model, "effort": system2.effort, "mode": snapshot.mode}


def _problem(text: str | None) -> str | None:
    """A saved error without a path of this machine."""
    return None if text is None else problem_text(text)


def _candidate(facts: Json | None, candidate_id: str | None) -> Json | None:
    """A candidate among the saved facts of a case."""
    if facts is None or candidate_id is None:
        return None
    return next((one for one in facts["candidates"] if one["id"] == candidate_id), None)


# Runs


def _run_rows(session: Session, *where: Condition) -> list[Json]:
    """Runs as the API gives them, the newest first, at most a hundred."""
    runs, cases, ledger, attempts = store.runs.c, store.cases.c, store.ledger.c, store.attempts.c
    query = (
        sa.select(store.runs)
        .where(*where)
        .order_by(runs.created_at.desc(), sa.text("runs.rowid DESC"))
        .limit(_NEWEST_RUNS)
    )
    found = session.execute(query).mappings().all()
    ids = [row["id"] for row in found]

    states: dict[str, dict[str, int]] = defaultdict(dict)
    by_state = (
        sa.select(cases.run_id, cases.state, sa.func.count())
        .where(cases.run_id.in_(ids))
        .group_by(cases.run_id, cases.state)
    )
    for run_id, state, count in session.execute(by_state):
        states[run_id][state] = count
    by_run = (
        sa.select(ledger.run_id, sa.func.sum(ledger.amount_cents))
        .where(ledger.run_id.in_(ids))
        .group_by(ledger.run_id)
    )
    posted = {run_id: cents for run_id, cents in session.execute(by_run)}
    spent = (
        sa.select(attempts.run_id, *_costs())
        .where(attempts.run_id.in_(ids))
        .group_by(attempts.run_id)
    )
    costs = {row["run_id"]: row for row in session.execute(spent).mappings()}
    names = _names(session, [row["started_by"] for row in found])
    return [
        {
            "run_id": row["id"],
            "kind": row["kind"],
            "created_at": row["created_at"],
            "started_by": _actor(names, row["started_by"]),
            "book_id": row["book_id"],
            **_choices(RunSnapshot.model_validate(row["snapshot"])),
            "cases": sum(states[row["id"]].values()),
            "states": states[row["id"]],
            "posted_cents": posted.get(row["id"], 0),
            "cost_nusd": costs[row["id"]]["cost_nusd"] if row["id"] in costs else 0,
            "unknown_costs": costs[row["id"]]["unknown_costs"] if row["id"] in costs else 0,
        }
        for row in found
    ]


def _run(session: Session, run_id: str) -> Json:
    """One run that exists."""
    found = _run_rows(session, store.runs.c.id == run_id)
    if not found:
        raise store.NotFound(f"no run {run_id}")
    return found[0]


def list_runs(session: Session, *, actor: str) -> Json:
    """The newest runs, and how many there are."""
    require(session, actor=actor, action="view")
    total = session.scalar(sa.select(sa.func.count()).select_from(store.runs))
    return {"runs": _run_rows(session), "total": total}


# Cases


def _same_case(table: sa.Table) -> Condition:
    """Whether a row of the table belongs to the row of `cases`."""
    return sa.and_(table.c.run_id == store.cases.c.run_id, table.c.case_id == store.cases.c.case_id)


def _case_rows(session: Session, *where: Condition) -> list[Json]:
    """Cases as the lists give them, by run (newest first) and ID; always four queries."""
    cases, items = store.cases.c, store.review_items.c
    query = (
        sa.select(
            cases.run_id,
            cases.case_id,
            cases.book_id,
            cases.state,
            cases.facts,
            cases.reasons,
            cases.check_result,
            cases.final_candidate_id,
            cases.closed_without_person,
            cases.error,
            cases.created_at,
            cases.updated_at,
            store.runs.c.snapshot,
        )
        .join(store.runs, store.runs.c.id == cases.run_id)
        .where(*where)
        .order_by(store.runs.c.created_at.desc(), sa.text("runs.rowid DESC"), cases.case_id)
    )
    found = session.execute(query).mappings().all()

    reviews = (
        sa.select(
            items.run_id,
            items.case_id,
            items.id,
            items.cause,
            items.status,
            items.proposed_candidate_id,
            items.created_at,
        )
        .join(store.cases, _same_case(store.review_items))
        .where(*where)
        .order_by(sa.text("review_items.rowid"))
    )
    # The newest item of a case comes last and stays.
    newest = {(row["run_id"], row["case_id"]): row for row in session.execute(reviews).mappings()}
    entries = (
        sa.select(store.ledger.c.run_id, store.ledger.c.case_id, store.ledger.c.amount_cents)
        .join(store.cases, _same_case(store.ledger))
        .where(*where)
    )
    posted = {(run_id, case_id): cents for run_id, case_id, cents in session.execute(entries)}
    spent = (
        sa.select(store.attempts.c.run_id, store.attempts.c.case_id, *_costs())
        .join(store.cases, _same_case(store.attempts))
        .where(*where)
        .group_by(store.attempts.c.run_id, store.attempts.c.case_id)
    )
    costs = {(row["run_id"], row["case_id"]): row for row in session.execute(spent).mappings()}
    return [
        _case_row(
            row,
            item=newest.get(key),
            posted_cents=posted.get(key),
            costs=costs.get(key),
        )
        for row in found
        for key in [(row["run_id"], row["case_id"])]
    ]


def _case_row(
    row: sa.RowMapping,
    *,
    item: sa.RowMapping | None,
    posted_cents: int | None,
    costs: sa.RowMapping | None,
) -> Json:
    """One case, with its newest review item, its posting and its costs."""
    facts, check = row["facts"], row["check_result"]
    waits = item is not None and item["status"] == "open"
    return {
        "run_id": row["run_id"],
        "case_id": row["case_id"],
        "book_id": row["book_id"],
        **_choices(RunSnapshot.model_validate(row["snapshot"])),
        "state": row["state"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "reasons": row["reasons"] or [],
        "cause": None if item is None else item["cause"],
        "review_item_id": item["id"] if item is not None and waits else None,
        "waiting_since": item["created_at"] if item is not None and waits else None,
        "amount_at_stake_cents": None if facts is None else facts["amount_at_stake_cents"],
        "proposed": None if item is None else _candidate(facts, item["proposed_candidate_id"]),
        "final": _candidate(facts, row["final_candidate_id"]),
        "posted_cents": posted_cents,
        "closed_without_person": row["closed_without_person"],
        "check": None if check is None else check["status"],
        "error": _problem(row["error"]),
        "attempts": 0 if costs is None else costs["attempts"],
        "cost_nusd": 0 if costs is None else costs["cost_nusd"],
        "unknown_costs": 0 if costs is None else costs["unknown_costs"],
    }


def list_cases(session: Session, *, actor: str, run_id: str | None, waiting: bool) -> Json:
    """The cases that wait for a person, or those of a run: the given or the newest with any."""
    require(session, actor=actor, action="view")
    if waiting:
        return {"run": None, "cases": _case_rows(session, store.cases.c.state == "in_review")}
    if run_id is None:
        runs = store.runs.c
        query = (
            sa.select(runs.id)
            .where(sa.exists().where(store.cases.c.run_id == runs.id))
            .order_by(runs.created_at.desc(), sa.text("runs.rowid DESC"))
            .limit(1)
        )
        run_id = session.scalar(query)
        if run_id is None:
            return {"run": None, "cases": []}
    run = _run(session, run_id)
    return {"run": run, "cases": _case_rows(session, store.cases.c.run_id == run_id)}


# One case


def _with_names(value: Any, names: Mapping[str, str]) -> Any:  # noqa: ANN401 - saved JSON
    """A saved value with the names back in each of its texts, for people who are signed in."""
    if isinstance(value, str):
        return restore(value, names)
    if isinstance(value, dict):
        return {key: _with_names(item, names) for key, item in value.items()}
    if isinstance(value, list):
        return [_with_names(item, names) for item in value]
    return value


def read_case(
    session: Session, *, actor: str, run_id: str, case_id: str, refund_case: RefundCase | None
) -> Json:
    """Everything about a case but DBOS's steps; `timeline` has the attempts only."""
    require(session, actor=actor, action="view")
    cases = store.cases.c
    this = (cases.run_id == run_id, cases.case_id == case_id)
    row = session.execute(sa.select(store.cases).where(*this)).mappings().first()
    if row is None:
        raise store.NotFound(f"no case {case_id} in run {run_id}")

    attempts = _attempts(session, run_id, case_id)
    items, ledger = store.review_items.c, store.ledger.c
    reviews = (
        session.execute(
            sa.select(store.review_items)
            .where(items.run_id == run_id, items.case_id == case_id)
            .order_by(sa.text("review_items.rowid"))
        )
        .mappings()
        .all()
    )
    decided = store.decisions.c.review_item_id.in_([item["id"] for item in reviews])
    decisions = {
        found["review_item_id"]: found
        for found in session.execute(sa.select(store.decisions).where(decided)).mappings()
    }
    entry = (
        session.execute(
            sa.select(store.ledger).where(ledger.run_id == run_id, ledger.case_id == case_id)
        )
        .mappings()
        .first()
    )
    guardrails = store.guardrail_events.c
    events = (
        sa.select(*(guardrails[name] for name in _GUARDRAIL_FIELDS))
        .where(guardrails.run_id == run_id, guardrails.case_id == case_id)
        .order_by(guardrails.id)
    )
    deciders = [found["decided_by"] for found in decisions.values()]
    names = _names(session, deciders + ([] if entry is None else [entry["decided_by"]]))
    open_item = next((item["id"] for item in reviews if item["status"] == "open"), None)
    traceparent: str | None = row["traceparent"]
    check = _check(session, row["check_result"], row["proposal"], attempts)
    placeholders = store.load_names(session, run_id=run_id, case_id=case_id)
    return {
        "run": _run(session, run_id),
        "case": _case_rows(session, *this)[0],
        "refund_case": None if refund_case is None else refund_case.model_dump(mode="json"),
        "facts": row["facts"],
        "thresholds": store.load_snapshot(session, run_id=run_id).thresholds.model_dump(),
        "system1": _system1(row["facts"], row["s1_result"]),
        "proposal": _with_names(row["proposal"], placeholders),
        "check": _with_names(check, placeholders),
        "guardrails": [dict(event) for event in session.execute(events).mappings()],
        "attempts": [{name: attempt[name] for name in _ATTEMPT_FIELDS} for attempt in attempts],
        "reviews": [_review(item, decisions.get(item["id"]), names) for item in reviews],
        "may_decide": None if open_item is None else _may_decide(session, actor, open_item),
        "ledger": None if entry is None else _ledger_entry(entry, names),
        "trace_id": None if traceparent is None else traceparent.split("-")[1],
        "active_ms": row["active_ms"],
        "timeline": [
            {
                "source": "attempt",
                "name": attempt["purpose"],
                "workflow_id": attempt["workflow_id"],
                "started_at": attempt["started_at"],
                "finished_at": attempt["finished_at"],
                "status": attempt["status"],
                "process_id": attempt["process_id"],
                "attempt_id": attempt["id"],
            }
            for attempt in attempts
        ],
    }


def read_questions(
    session: Session, *, actor: str, run_id: str, case_id: str, settings: Settings
) -> Json:
    """A person's own questions about a case, and how many more there can be."""
    require(session, actor=actor, action="view")
    cases = store.cases.c
    is_there = sa.exists().where(cases.run_id == run_id, cases.case_id == case_id)
    if not session.scalar(sa.select(is_there)):
        raise store.NotFound(f"no case {case_id} in run {run_id}")
    limits = settings.questions
    left = store.questions_left(
        session, run_id=run_id, case_id=case_id, asked_by=actor, limits=limits
    )
    asked = store.read_questions(
        session, run_id=run_id, case_id=case_id, asked_by=actor, limits=limits
    )
    return {
        "off_reason": "replay" if settings.model_mode == "replay" else None,
        "left_case": left.case,
        "left_today": left.day,
        "questions": [asdict(question) for question in asked],
    }


def _attempts(session: Session, run_id: str, case_id: str) -> list[Json]:
    """The attempts of a case, oldest first, without the saved responses."""
    columns = store.attempts.c
    query = (
        sa.select(columns.workflow_id, *(columns[name] for name in _ATTEMPT_FIELDS))
        .where(columns.run_id == run_id, columns.case_id == case_id)
        .order_by(columns.started_at, sa.text("attempts.rowid"))
    )
    return [{**row, "error": _problem(row["error"])} for row in session.execute(query).mappings()]


def _system1(facts: Json | None, result: Json | None) -> Json | None:
    """System 1's answers, and its choice in each order of the options."""
    if facts is None or result is None:
        return None
    known, answers = Facts.model_validate(facts), S1Result.model_validate(result)
    return {
        "result": result,
        "choice_a": first_choice(known, answers.order_a),
        "choice_b": first_choice(known, answers.order_b),
    }


def _check(
    session: Session, check: Json | None, proposal: Json | None, attempts: Sequence[Json]
) -> Json | None:
    """The newest check, with Jev's numbers if they belong to System 2's newest answer."""
    if check is None:
        return None
    done = [attempt for attempt in reversed(attempts) if attempt["status"] == "completed"]
    revision = next((one["revision"] for one in done if one["purpose"] == "system2"), None)
    checked = next(
        (one["id"] for one in done if one["purpose"] == "check" and one["revision"] == revision),
        None,
    )
    support, claims = None, []
    if checked is not None:
        columns = store.attempts.c
        saved = session.scalar(sa.select(columns.response).where(columns.id == checked)) or {}
        scores = {name: one.get("noul") for name, one in saved.get("answers", {}).items()}
        support = scores.get("supports_candidate")
        count = 0 if proposal is None else len(proposal["claims"])
        claims = [scores.get(f"claim_{number}") for number in range(count)]
    return {**check, "support_score": support, "claim_scores": claims}


def _review(item: sa.RowMapping, decision: sa.RowMapping | None, names: Mapping[str, str]) -> Json:
    """A review item with its decision."""
    fields = ("id", "previous_item_id", "cause", "reasons", "proposed_candidate_id", "status")
    decided = None
    if decision is not None:
        decided = {
            "kind": decision["kind"],
            "candidate_id": decision["candidate_id"],
            "status": decision["status"],
            "void_reason": decision["void_reason"],
            "decided_by": _actor(names, decision["decided_by"]),
            "decided_at": decision["decided_at"],
            "finished_at": decision["finished_at"],
        }
    return {
        **{name: item[name] for name in fields},
        "created_at": item["created_at"],
        "decision": decided,
    }


def _may_decide(session: Session, actor: str, review_item_id: str) -> Json:
    """Whether the person who asks may decide the open item, and if not, why."""
    try:
        require_decision(session, actor=actor, review_item_id=review_item_id)
    except PermissionDenied as refusal:
        return {"allowed": False, "code": refusal.code, "message": str(refusal)}
    return {"allowed": True, "code": None, "message": None}


def _ledger_entry(entry: sa.RowMapping, names: Mapping[str, str]) -> Json:
    """An entry of the ledger, with who decided it."""
    found = {name: value for name, value in entry.items() if name not in ("run_id", "case_id")}
    return found | {"decided_by": _actor(names, entry["decided_by"])}


# DBOS's steps


class Steps:
    """Reads the steps that DBOS has saved; may be used from several threads."""

    def __init__(self, settings: Settings) -> None:
        """Connect to nothing yet: there may be no database."""
        self._path = settings.dbos_db_path
        self._url = dbos_url(settings)
        self._lock = threading.Lock()
        self._client: DBOSClient | None = None

    def close(self) -> None:
        """Let the connection go."""
        with self._lock:
            client, self._client = self._client, None
        if client is not None:
            client.destroy()

    def _connected(self) -> DBOSClient | None:
        """The client, or `None` without a database, because connecting would create one."""
        with self._lock:
            if self._client is None and self._path.is_file() and self._path.stat().st_size > 0:
                self._client = DBOSClient(
                    system_database_url=self._url,
                    application_name=APPLICATION,
                    retry_connection_errors=False,
                )
            return self._client

    def add_to(self, case: Json) -> None:
        """Put the steps of a case and of its decisions into its timeline, by time."""
        steps = self._of(
            [
                case_workflow_id(case["case"]["run_id"], case["case"]["case_id"]),
                *(decision_workflow_id(item["id"]) for item in case["reviews"]),
            ]
        )
        case["steps_known"] = steps is not None
        case["timeline"] = sorted(
            [*(steps or []), *case["timeline"]], key=lambda entry: entry["started_at"]
        )

    def _of(self, workflow_ids: Sequence[str]) -> list[Json] | None:
        """The steps of these workflows, or `None` if they cannot be read."""
        try:
            client = self._connected()
            if client is None:
                return None
            return [
                {
                    "source": "step",
                    "name": step["function_name"],
                    "workflow_id": workflow_id,
                    "started_at": step["started_at_epoch_ms"],
                    "finished_at": step["completed_at_epoch_ms"],
                    "status": "done" if step["error"] is None else "error",
                    "process_id": None,
                    "attempt_id": None,
                }
                for workflow_id in workflow_ids
                for step in client.list_workflow_steps(workflow_id)
                if step["started_at_epoch_ms"] is not None
            ]
        except Exception as error:
            _log.warning("the steps of a case could not be read (%s)", type(error).__name__)
            return None


# Totals and the audit log


def read_totals(session: Session, *, actor: str, settings: Settings) -> Json:
    """What waits, the costs, the book and the armed crash points, over all runs."""
    require(session, actor=actor, action="view")
    attempts, cases = store.attempts.c, store.cases.c
    ledger, points = store.ledger.c, store.crash_points.c
    waiting = session.scalar(
        sa.select(sa.func.count()).select_from(store.cases).where(cases.state == "in_review")
    )
    unknown = sa.case((attempts.cost_nusd.is_(None), attempts.reserve_nusd), else_=0)
    query = (
        sa.select(
            attempts.model, attempts.mode, *_costs(), sa.func.sum(unknown).label("reserved_nusd")
        )
        .group_by(attempts.model, attempts.mode)
        .order_by(attempts.model, attempts.mode)
    )
    models = [dict(row) for row in session.execute(query).mappings()]
    live = [row for row in models if row["mode"] == "live"]
    budget = {
        name: sum(row[name] for row in live)
        for name in ("cost_nusd", "unknown_costs", "reserved_nusd")
    }

    book_id = store.current_book(session)
    book = (
        session.execute(sa.select(store.books).where(store.books.c.id == book_id)).mappings().one()
    )
    entries, posted = session.execute(
        sa.select(sa.func.count(), sa.func.coalesce(sa.func.sum(ledger.amount_cents), 0)).where(
            ledger.book_id == book_id
        )
    ).one()
    armed_query = (
        sa.select(points.name, points.case_id, points.system, points.armed_by, points.armed_at)
        .where(points.cleared_at.is_(None))
        .order_by(points.id)
    )
    armed = session.execute(armed_query).mappings().all()
    names = _names(session, [book["opened_by"], *(point["armed_by"] for point in armed)])
    return {
        "mode": settings.model_mode,
        "waiting": waiting,
        "budget": {"limit_nusd": settings.budget_nusd, **budget},
        "models": [
            {name: value for name, value in row.items() if name != "reserved_nusd"}
            for row in models
        ],
        "book": {
            "id": book_id,
            "opened_at": book["opened_at"],
            "opened_by": _actor(names, book["opened_by"]),
            "entries": entries,
            "posted_cents": posted,
            "limit_cents": settings.limits.book_limit_cents,
        },
        "crash_points": [
            {**point, "armed_by": _actor(names, point["armed_by"])} for point in armed
        ],
    }


def read_log(session: Session, *, actor: str, limit: int, before: int | None) -> Json:
    """A page of the audit log, the newest entries first."""
    entries = read_audit(session, actor=actor, limit=limit, before_id=before)
    names = _names(session, [entry.actor for entry in entries])
    return {
        "entries": [{**asdict(entry), "actor": _actor(names, entry.actor)} for entry in entries]
    }
