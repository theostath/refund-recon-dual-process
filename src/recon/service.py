"""What people, the evaluation and outside clients can ask for (contract sections 4, 6 and 7).

Every function checks the permission in the transaction that does the work, and queues the work in
DBOS after the commit. `tests/t10_workflows/INTERFACE.md` gives the exact behaviour.
"""

import time
import uuid
from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import dataclass
from typing import Any, Literal, get_args

import sqlalchemy as sa
from sqlalchemy.orm import Session

from recon import store, tracing
from recon.clients import Interface, authorize
from recon.config import RunSnapshot, Settings
from recon.domain import (
    FINAL_STATES,
    Candidate,
    CaseState,
    CheckResult,
    Decision,
    Facts,
    Reason,
    case_workflow_id,
    outside_run_id,
)
from recon.facts import RefundCase
from recon.generate import load_served
from recon.identity import clock_ms, hash_token
from recon.models import choose_system2
from recon.permissions import require, require_decision
from recon.store import RunStart
from recon.telemetry import bind, save_traceparent
from recon.workflows import LEDGER_CRASH_POINT, MODEL_CRASH_POINTS, POSTING, Arm, WorkQueue

Refusal = Literal["unknown", "open", "posted"]
LimitReached = Literal["active", "waiting", "daily"]

_ACTIVE_STATES = ("queued", "investigating", "decision_queued")
_MAX_ACTIVE = 3
_MAX_WAITING = 10
_DAILY_NUSD = 250_000_000
_RESERVE_NUSD = 50_000_000
_DAY_MS = 86_400_000
_POLL_SECONDS = 0.05


class ClientLimit(Exception):
    """A client has reached one of its limits; nothing was started or saved."""

    def __init__(self, limit: LimitReached) -> None:
        """Name the limit."""
        super().__init__(f"the client's {limit} limit is reached")
        self.limit = limit


class RequestMismatch(Exception):
    """A request key was used again for another case."""


class QuestionsOff(Exception):
    """Nobody can ask about a case here; `reason` says why."""

    def __init__(self, reason: Literal["replay"]) -> None:
        """Keep the reason."""
        super().__init__(f"questions are off: {reason}")
        self.reason = reason


@dataclass(frozen=True)
class Attempt:
    """One attempt at a model call."""

    id: str
    purpose: str
    turn: int
    revision: int
    output_try: int
    attempt_number: int
    process_id: int
    status: str
    model: str
    reserve_nusd: int
    cost_nusd: int | None


@dataclass(frozen=True)
class CaseView:
    """A case as people see it."""

    run_id: str
    case_id: str
    state: CaseState
    model: str
    effort: str
    reasons: tuple[Reason, ...]
    cause: str | None
    proposed_candidate_id: str | None
    review_item_id: str | None  # only while it is open
    error: str | None
    trace_id: str | None
    active_ms: int
    attempts: tuple[Attempt, ...]
    cost_nusd: int
    unknown_costs: int


@dataclass(frozen=True)
class Investigation:
    """An investigation as its client sees it: never any free text."""

    handle: str
    case_id: str
    refused: Refusal | None
    state: CaseState | None = None
    candidate: Candidate | None = None
    reasons: tuple[Reason, ...] = ()
    check: str | None = None
    cost_nusd: int = 0
    unknown_costs: int = 0


class Service:
    """The one way to start, decide, cancel and look; may be used from several threads."""

    def __init__(self, settings: Settings, *, cases: Sequence[RefundCase] | None = None) -> None:
        """Create the application database if it is missing; `cases` are those that can start."""
        self._settings = settings
        self._case_ids = tuple(case.id for case in (load_served() if cases is None else cases))
        self._engine = store.make_engine(settings.app_db_path)
        store.init_db(self._engine)
        self._work = WorkQueue(settings, self._engine)

    def close(self) -> None:
        """Let the connections go."""
        self._work.close()
        self._engine.dispose()

    # People, and the evaluation

    def start_run(
        self,
        *,
        actor: str,
        case_ids: Sequence[str] | None = None,
        model: str | None = None,
        effort: str | None = None,
    ) -> RunStart:
        """Start the given cases, or all, leaving out those that are open or posted."""
        with store.write_session(self._engine) as session:
            require(session, actor=actor, action="start_run")
            chosen = self._case_ids if case_ids is None else case_ids
            self._require_known(chosen)
            started = store.create_run(
                session,
                run_id=uuid.uuid4().hex,
                kind="full",
                started_by=actor,
                snapshot=self._snapshot(model, effort),
                case_ids=chosen,
            )
            _trace_starts(session, started)
        self._queue_starts(started)
        return started

    def start_evaluation(
        self,
        *,
        case_ids: Sequence[str],
        snapshot: RunSnapshot,
        book_id: int,
        arm: Arm = "both",
        repeat: int = 0,
        split: str | None = None,
        manifest_hash: str | None = None,
    ) -> RunStart:
        """Start cases for the evaluation, all or none, in a book that the caller opened."""
        if arm not in get_args(Arm):
            raise ValueError(f"unknown arm: {arm!r}")
        if not snapshot.reduce_personal_data and split != "development":
            raise ValueError("only an evaluation of the development split can leave names in")
        self._require_known(case_ids)
        with store.write_session(self._engine) as session:
            started = store.create_run(
                session,
                run_id=uuid.uuid4().hex,
                kind="evaluation",
                started_by="cli:local",
                snapshot=snapshot,
                case_ids=case_ids,
                book_id=book_id,
                on_unavailable="refuse",
            )
            session.execute(
                sa.update(store.runs)
                .where(store.runs.c.id == started.run_id)
                .values(arm=arm, repeat=repeat, split=split, manifest_hash=manifest_hash)
            )
            _trace_starts(session, started)
        self._queue_starts(started)
        return started

    def decide(self, *, actor: str, review_item_id: str, decision: Decision) -> None:
        """Save a person's decision; the worker carries it out."""
        with store.write_session(self._engine) as session:
            require_decision(session, actor=actor, review_item_id=review_item_id)
            case = _case_of_item(session, review_item_id)
            with (
                bind(run_id=case["run_id"], case_id=case["case_id"]),
                tracing.span(
                    "case.decide",
                    {"actor": actor, "decision": decision.kind},
                    parent=case["traceparent"],
                ),
            ):
                store.queue_decision(
                    session, review_item_id=review_item_id, decision=decision, actor=actor
                )
        self._work.submit(decisions=[review_item_id])

    def cancel_case(self, *, actor: str, run_id: str, case_id: str) -> None:
        """Cancel a case that has no decision yet."""
        with store.write_session(self._engine) as session:
            require(session, actor=actor, action="cancel_case")
            store.cancel_case(session, run_id=run_id, case_id=case_id, actor=actor)

    def ask_question(self, *, actor: str, run_id: str, case_id: str, question: str) -> str:
        """Save a person's question about a case and give its ID; the worker answers it."""
        limits = self._settings.questions
        text = question.strip()
        if not 1 <= len(text) <= limits.max_chars:
            raise ValueError(f"a question has 1 to {limits.max_chars} characters")
        with store.write_session(self._engine) as session:
            require(session, actor=actor, action="ask")
            if self._settings.model_mode == "replay":
                raise QuestionsOff("replay")
            question_id = store.save_question(
                session,
                run_id=run_id,
                case_id=case_id,
                asked_by=actor,
                question=text,
                limits=limits,
            )
        self._work.submit(questions=[question_id])
        return question_id

    def open_book(self, *, actor: str) -> int:
        """Open a new book, which becomes the current one."""
        with store.write_session(self._engine) as session:
            require(session, actor=actor, action="open_book")
            return store.open_book(session, actor=actor)

    def arm_crash_point(
        self,
        *,
        actor: str,
        name: str,
        case_id: str,
        system: Literal["system1", "system2"] | None = None,
    ) -> None:
        """Make the worker end itself once, at one point of one case."""
        with store.write_session(self._engine) as session:
            require(session, actor=actor, action="arm_crash_point")
            if name not in (*MODEL_CRASH_POINTS, LEDGER_CRASH_POINT):
                raise ValueError(f"no crash point {name!r}")
            if name == LEDGER_CRASH_POINT and system is not None:
                raise ValueError(f"the crash point {name} belongs to no system")
            if name != LEDGER_CRASH_POINT and system not in ("system1", "system2"):
                raise ValueError(f"the crash point {name} needs system1 or system2")
            self._require_known([case_id])
            session.execute(
                sa.insert(store.crash_points).values(
                    name=name,
                    case_id=case_id,
                    system=system or POSTING,
                    armed_by=actor,
                    armed_at=clock_ms(None),
                )
            )
            store.write_audit(
                session,
                actor=actor,
                action="crash_point.arm",
                target=case_id,
                detail={"name": name, "system": system or POSTING},
            )

    def get_case(
        self,
        *,
        actor: str,
        run_id: str,
        case_id: str,
        until: Collection[CaseState] = (),
        timeout: float = 0,
    ) -> CaseView:
        """The case, once its state is one of `until` or the time is over."""

        def look() -> CaseView:
            with store.read_session(self._engine) as session:
                require(session, actor=actor, action="view")
                return _case_view(session, run_id, case_id)

        return _wait(look, lambda view: not until or view.state in until, timeout)

    # Outside clients

    def start_investigation(
        self, *, token: str, interface: Interface, case_id: str, request_key: str
    ) -> Investigation:
        """Start one case for a client, or give what the same request gave before."""
        with store.write_session(self._engine) as session:
            grant = authorize(
                session, token=token, interface=interface, scope="investigations:create"
            )
            client_id = grant.client_id
            handle = outside_run_id(interface, client_id, request_key)
            content = hash_token(case_id)
            columns = store.client_requests.c
            earlier = session.scalar(
                sa.select(columns.content_hash).where(
                    columns.client_id == client_id,
                    columns.interface == interface,
                    columns.request_key == request_key,
                )
            )
            if earlier is not None:
                if earlier != content:
                    raise RequestMismatch("this request key was used for another case")
                return read_investigation(session, client_id, handle)

            started, refused = self._start_outside(session, client_id, handle, case_id)
            if started is not None:
                _check_limits(session, client_id, starting=handle)
                _trace_starts(session, started)
            session.execute(
                sa.insert(store.client_requests).values(
                    client_id=client_id,
                    interface=interface,
                    request_key=request_key,
                    content_hash=content,
                    run_id=handle,
                    case_id=case_id,
                    outcome=refused,
                    reserve_nusd=0 if started is None else _RESERVE_NUSD,
                    created_at=clock_ms(None),
                )
            )
            found = read_investigation(session, client_id, handle)
        if started is not None:
            self._queue_starts(started)
        return found

    def get_investigation(
        self, *, token: str, interface: Interface, handle: str, timeout: float = 0
    ) -> Investigation:
        """A client's own investigation, once a person or nobody has to act, or time is over."""

        def look() -> Investigation:
            with store.read_session(self._engine) as session:
                grant = authorize(
                    session, token=token, interface=interface, scope="investigations:read"
                )
                return read_investigation(session, grant.client_id, handle)

        def rests(found: Investigation) -> bool:
            return found.refused is not None or found.state in {"in_review", *FINAL_STATES}

        return _wait(look, rests, timeout)

    def cancel_investigation(self, *, token: str, interface: Interface, handle: str) -> None:
        """Cancel a client's own investigation."""
        with store.write_session(self._engine) as session:
            grant = authorize(
                session, token=token, interface=interface, scope="investigations:create"
            )
            found = read_investigation(session, grant.client_id, handle)
            if found.refused is not None:
                raise store.StateConflict("the investigation was refused", "refused")
            store.cancel_case(
                session, run_id=handle, case_id=found.case_id, actor=f"client:{grant.client_id}"
            )

    # Starting

    def _snapshot(self, model: str | None = None, effort: str | None = None) -> RunSnapshot:
        """The settings of a new run, with the provider and case limit of its model."""
        snapshot = self._settings.snapshot()
        return choose_system2(snapshot, model or snapshot.system2.model, effort)

    def _require_known(self, case_ids: Iterable[str]) -> None:
        """Refuse a case that this service does not have."""
        for case_id in case_ids:
            if case_id not in self._case_ids:
                raise store.NotFound(f"no case {case_id}")

    def _start_outside(
        self, session: Session, client_id: str, run_id: str, case_id: str
    ) -> tuple[RunStart | None, Refusal | None]:
        """Save the run of a client, or say why the case cannot be started."""
        if case_id not in self._case_ids:
            return None, "unknown"
        try:
            started = store.create_run(
                session,
                run_id=run_id,
                kind="outside",
                started_by=f"client:{client_id}",
                client_id=client_id,
                snapshot=self._snapshot(),
                case_ids=[case_id],
                on_unavailable="refuse",
            )
        except store.CaseUnavailable as error:
            return None, error.why
        return started, None

    def _queue_starts(self, started: RunStart) -> None:
        """Queue the cases of a run that is committed."""
        self._work.submit(starts=[(started.run_id, case_id) for case_id in started.queued])


def _wait[T](look: Callable[[], T], enough: Callable[[T], bool], timeout: float) -> T:
    """Look again until it is enough or the time is over, and give the last look."""
    deadline = time.monotonic() + timeout
    while True:
        found = look()
        left = deadline - time.monotonic()
        if left <= 0 or enough(found):
            return found
        time.sleep(min(_POLL_SECONDS, left))


def _trace_starts(session: Session, started: RunStart) -> None:
    """Begin the trace of each case, if this process traces."""
    for case_id in started.queued:
        where = {"run_id": started.run_id, "case_id": case_id}
        with (
            bind(**where, workflow_id=case_workflow_id(**where)),
            tracing.span("case.start", link=""),
        ):
            save_traceparent(session, **where)


# Limits of a client


def _check_limits(session: Session, client_id: str, *, starting: str) -> None:
    """Refuse the run that is starting if the client has too many or too costly ones."""
    query = (
        sa.select(store.cases.c.run_id, store.cases.c.state)
        .join(store.runs, store.runs.c.id == store.cases.c.run_id)
        .where(store.runs.c.client_id == client_id, store.runs.c.id != starting)
    )
    states = [(str(row.run_id), str(row.state)) for row in session.execute(query)]
    active = [run_id for run_id, state in states if state in _ACTIVE_STATES]
    if len(active) >= _MAX_ACTIVE:
        raise ClientLimit("active")
    if sum(state == "in_review" for _, state in states) >= _MAX_WAITING:
        raise ClientLimit("waiting")

    now = clock_ms(None)
    midnight = now - now % _DAY_MS
    attempts = store.attempts.c
    total = _live_cost(session, attempts.client_id == client_id, attempts.started_at >= midnight)
    for run_id in active:
        total += max(0, _RESERVE_NUSD - _live_cost(session, attempts.run_id == run_id))
    if total + _RESERVE_NUSD > _DAILY_NUSD:
        raise ClientLimit("daily")


def _live_cost(session: Session, *where: sa.ColumnElement[bool]) -> int:
    """What live attempts cost, an unknown cost counting as its reserve."""
    columns = store.attempts.c
    counted = sa.func.coalesce(columns.cost_nusd, columns.reserve_nusd)
    query = sa.select(sa.func.coalesce(sa.func.sum(counted), 0))
    return int(session.execute(query.where(columns.mode == "live", *where)).scalar_one())


# Views


def _case_of_item(session: Session, review_item_id: str) -> sa.RowMapping:
    """The run, case and trace of a review item that exists."""
    items, cases = store.review_items.c, store.cases.c
    query = (
        sa.select(cases.run_id, cases.case_id, cases.traceparent)
        .join(
            store.review_items,
            sa.and_(items.run_id == cases.run_id, items.case_id == cases.case_id),
        )
        .where(items.id == review_item_id)
    )
    return session.execute(query).mappings().one()


def _case(session: Session, run_id: str, case_id: str) -> sa.RowMapping:
    """The row of a case."""
    columns = store.cases.c
    query = sa.select(store.cases).where(columns.run_id == run_id, columns.case_id == case_id)
    row = session.execute(query).mappings().first()
    if row is None:
        raise store.NotFound(f"no case {case_id} in run {run_id}")
    return row


def _newest_item(session: Session, run_id: str, case_id: str) -> sa.RowMapping | None:
    """The review item of a case that was opened last."""
    columns = store.review_items.c
    query = (
        sa.select(store.review_items)
        .where(columns.run_id == run_id, columns.case_id == case_id)
        .order_by(sa.text("review_items.rowid DESC"))
        .limit(1)
    )
    return session.execute(query).mappings().first()


def _attempts(session: Session, run_id: str, case_id: str) -> tuple[Attempt, ...]:
    """The attempts of a case, oldest first."""
    columns = store.attempts.c
    query = (
        sa.select(*(columns[name] for name in Attempt.__dataclass_fields__))
        .where(columns.run_id == run_id, columns.case_id == case_id)
        .order_by(columns.started_at, sa.text("attempts.rowid"))
    )
    return tuple(Attempt(**row) for row in session.execute(query).mappings())


def _costs(attempts: Iterable[Attempt]) -> dict[str, int]:
    """The known cost, and how many attempts have none."""
    costs = [attempt.cost_nusd for attempt in attempts]
    known = [cost for cost in costs if cost is not None]
    return {"cost_nusd": sum(known), "unknown_costs": len(costs) - len(known)}


def _case_view(session: Session, run_id: str, case_id: str) -> CaseView:
    """All that a person sees of a case."""
    case = _case(session, run_id, case_id)
    item = _newest_item(session, run_id, case_id)
    system2 = store.load_snapshot(session, run_id=run_id).system2
    attempts = _attempts(session, run_id, case_id)
    traceparent: str | None = case["traceparent"]
    return CaseView(
        run_id=run_id,
        case_id=case_id,
        state=case["state"],
        model=system2.model,
        effort=system2.effort,
        reasons=tuple(case["reasons"] or ()),
        cause=None if item is None else item["cause"],
        proposed_candidate_id=None if item is None else item["proposed_candidate_id"],
        review_item_id=item["id"] if item is not None and item["status"] == "open" else None,
        error=case["error"],
        trace_id=None if traceparent is None else traceparent.split("-")[1],
        active_ms=case["active_ms"],
        attempts=attempts,
        **_costs(attempts),
    )


def read_investigation(session: Session, client_id: str, handle: str) -> Investigation:
    """What a client may know of its own investigation."""
    columns = store.client_requests.c
    query = sa.select(columns.case_id, columns.outcome).where(
        columns.run_id == handle, columns.client_id == client_id
    )
    request = session.execute(query).first()
    if request is None:
        raise store.NotFound("no such investigation")
    case_id = str(request.case_id)
    if request.outcome is not None:
        return Investigation(handle=handle, case_id=case_id, refused=request.outcome)

    case = _case(session, handle, case_id)
    item = _newest_item(session, handle, case_id)
    chosen: str | None = case["final_candidate_id"]
    if chosen is None and item is not None:
        chosen = item["proposed_candidate_id"]
    check = case["check_result"]
    return Investigation(
        handle=handle,
        case_id=case_id,
        refused=None,
        state=case["state"],
        candidate=_candidate(case["facts"], chosen),
        reasons=tuple(case["reasons"] or ()),
        check=None if check is None else CheckResult.model_validate(check).status,
        **_costs(_attempts(session, handle, case_id)),
    )


def _candidate(facts: Any, candidate_id: str | None) -> Candidate | None:  # noqa: ANN401 - saved JSON
    """A candidate among the saved facts of a case."""
    if facts is None or candidate_id is None:
        return None
    found = Facts.model_validate(facts).candidates
    return next((one for one in found if one.id == candidate_id), None)
