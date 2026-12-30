"""What happens to a case, a decision and a question, as DBOS workflows (contract sections 3 and 4).

A workflow only follows the results of its steps. Each step that changes a case is one datasource
transaction: the change, its rows and the step's checkpoint are committed together or not at all.
`tests/t10_workflows/INTERFACE.md` gives the exact behaviour. A question changes nothing but its own
row, as `tests/q1_questions/INTERFACE.md` says.
"""

import logging
import os
import pickle
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any, Literal, NoReturn, cast

import httpx2
import sqlalchemy as sa
from dbos import DBOS, DBOSClient, SQLAlchemyDatasource
from pydantic import BaseModel
from sqlalchemy.orm import Session
from typesafe_sdk import Choice, Noul

from recon import store, tracing
from recon.config import RunSnapshot, Settings
from recon.domain import (
    QUESTION,
    CheckResult,
    Facts,
    Handoff,
    Proposal,
    Reason,
    S1Result,
    case_workflow_id,
    decision_workflow_id,
    question_workflow_id,
)
from recon.facts import RefundCase, compute_facts
from recon.guardrails import GuardrailEvent, check_input
from recon.identity import clock_ms
from recon.models import (
    Call,
    InvalidOutput,
    LimitExceeded,
    ModelAccess,
    ModelError,
    ProviderError,
    ProviderPaused,
    RequestTooLarge,
    System1Answer,
    System2Answer,
    UnknownRequest,
)
from recon.outbox import withhold
from recon.permissions import PermissionDenied, require_decision
from recon.privacy import Detector, DetectorFailed, Reduced, reduce_case
from recon.questions import (
    QuestionAnswer,
    QuestionPrompt,
    Refusal,
    answer_problem,
    messages,
    question_settings,
    read_prompt,
    retry_messages,
    unusable,
)
from recon.router import may_close, route
from recon.system1 import assess
from recon.system2 import Conversation, Outcome, advance, failed, next_step, perform, start
from recon.telemetry import ScoreName, Telemetry, bind, save_traceparent

APPLICATION = "refund-recon"
APPLICATION_VERSION = "1"  # fixed, so that a new release takes over unfinished work
CASE_QUEUE = "cases"
DECISION_QUEUE = "decisions"
QUESTION_QUEUE = "questions"
CASE_WORKFLOW = "investigate_case"
DECISION_WORKFLOW = "carry_out_decision"
QUESTION_WORKFLOW = "answer_question"

WORKER = "system:worker"
LEDGER_CRASH_POINT = "after_ledger_commit_before_checkpoint"
MODEL_CRASH_POINTS = (
    "mid_model_call",
    "after_response_before_save",
    "after_save_before_checkpoint",
)
POSTING = "posting"  # the system that the ledger's crash point is saved with
CRASH_EXIT_CODE = 70

Arm = Literal["system1", "system2", "both"]
_NOT_REDUCED = (
    "this run was started without the reduction of personal data, so no model may see the case"
)
_QUESTION_TRIES = 2  # answers that code may refuse, and also provider attempts for each
_PAUSE_MARGIN_SECONDS = 0.1  # so that a pause is over when it has been waited out

_log = logging.getLogger(__name__)


# Giving work to DBOS


def dbos_url(settings: Settings) -> str:
    """Where DBOS keeps its own tables."""
    return f"sqlite:///{settings.dbos_db_path.as_posix()}"


class WorkQueue:
    """Queues saved starts, decisions and questions in DBOS; may be used from several threads."""

    def __init__(self, settings: Settings, engine: sa.Engine) -> None:
        """Connect to nothing yet: DBOS may have no tables."""
        self._path = settings.dbos_db_path
        self._url = dbos_url(settings)
        self._engine = engine
        self._lock = threading.Lock()
        self._client: DBOSClient | None = None

    def close(self) -> None:
        """Let the connection go."""
        with self._lock:
            client, self._client = self._client, None
        if client is not None:
            client.destroy()

    def submit_forgotten(self) -> None:
        """Queue every saved start, decision and question that is not marked as queued."""
        try:
            with store.read_session(self._engine) as session:
                starts = store.starts_without_workflow(session)
                decisions = store.decisions_without_workflow(session)
                questions = store.questions_without_workflow(session)
        except sa.exc.SQLAlchemyError as error:
            _log.warning("could not look for saved work (%s)", type(error).__name__)
            return
        self.submit(starts=starts, decisions=decisions, questions=questions)

    def submit(
        self,
        *,
        starts: Sequence[tuple[str, str]] = (),
        decisions: Sequence[str] = (),
        questions: Iterable[str] = (),
    ) -> None:
        """Queue saved work and mark it.

        Never raises an `Exception`: the work is saved, and the worker looks for what is not marked.
        Queuing twice is harmless, because the workflow ID is the same.
        """
        try:
            client = self._connected()
            if client is None:
                return
            queued_starts = [
                (run_id, case_id)
                for run_id, case_id in starts
                if self._enqueue(
                    client,
                    CASE_QUEUE,
                    CASE_WORKFLOW,
                    case_workflow_id(run_id, case_id),
                    run_id,
                    case_id,
                )
            ]
            queued_decisions = [
                item
                for item in decisions
                if self._enqueue(
                    client, DECISION_QUEUE, DECISION_WORKFLOW, decision_workflow_id(item), item
                )
            ]
            queued_questions = [
                question_id
                for question_id in questions
                if self._enqueue(
                    client,
                    QUESTION_QUEUE,
                    QUESTION_WORKFLOW,
                    question_workflow_id(question_id),
                    question_id,
                )
            ]
            if queued_starts or queued_decisions or queued_questions:
                with store.write_session(self._engine) as session:
                    for run_id, case_id in queued_starts:
                        store.mark_start_queued(session, run_id=run_id, case_id=case_id)
                    for item in queued_decisions:
                        store.mark_decision_queued(session, review_item_id=item)
                    for question_id in queued_questions:
                        store.mark_question_queued(session, question_id=question_id)
        except Exception as error:
            _log.warning("saved work was not queued yet (%s)", type(error).__name__)

    def cancel(self, starts: Sequence[tuple[str, str]]) -> None:
        """Cancel the workflows of these cases, as far as DBOS has them; for ever, and it raises."""
        client = self._connected()
        if client is not None and starts:
            client.cancel_workflows([case_workflow_id(*start) for start in starts])

    def _connected(self) -> DBOSClient | None:
        """The client, or `None` while no worker has made the DBOS database."""
        with self._lock:
            if self._client is None and _has_content(self._path):
                self._client = DBOSClient(
                    system_database_url=self._url,
                    application_name=APPLICATION,
                    retry_connection_errors=False,
                )
            return self._client

    @staticmethod
    def _enqueue(
        client: DBOSClient, queue: str, workflow: str, workflow_id: str, *arguments: str
    ) -> bool:
        """Queue one workflow, and say whether DBOS has it now."""
        try:
            client.enqueue(
                {
                    "queue_name": queue,
                    "workflow_name": workflow,
                    "workflow_id": workflow_id,
                    "app_version": APPLICATION_VERSION,
                },
                *arguments,
            )
        except Exception as error:
            _log.warning("%s was not queued yet (%s)", workflow_id, type(error).__name__)
            return False
        return True


def _has_content(path: Path) -> bool:
    """Whether the file exists and is not empty; looking with SQLite would create it."""
    try:
        return path.stat().st_size > 0
    except FileNotFoundError:
        return False


# Work from before the reduction of personal data


def stop_old_work(engine: sa.Engine, telemetry: sa.Engine, work: WorkQueue) -> None:
    """Give the open cases of old runs to a person, and never send their spans.

    The saved steps and spans of these runs have names in them. Call this before the sender
    recovers and before DBOS is launched, which would go on with those steps. An error must stop
    the worker. Doing it again changes nothing more.
    """
    with store.read_session(engine) as session:
        shown = store.runs_to_show(session)
        evaluations = store.reduced_evaluations(session)
        questions = store.questions_to_show(session)
        old = [start for start in store.open_cases(session) if start[0] not in shown]
    withhold(telemetry, runs=shown, evaluations=evaluations, questions=questions)
    work.cancel(old)  # first, so that a crash here leaves the cases open for the next start
    for run_id, case_id in old:
        with store.write_session(engine) as session:
            try:
                _give_to_person(session, run_id=run_id, case_id=case_id)
            except store.StateConflict:
                continue  # somebody has just cancelled it


def _give_to_person(session: Session, *, run_id: str, case_id: str) -> None:
    """Hand over an old case without the proposal that it may have had."""
    if _case_row(session, run_id, case_id)["state"] == "queued":
        store.start_investigating(session, run_id=run_id, case_id=case_id, actor=WORKER)
    store.send_to_review(
        session,
        run_id=run_id,
        case_id=case_id,
        cause="workflow_error",
        reasons=_case_row(session, run_id, case_id)["reasons"] or (),
        proposed_candidate_id=None,
        actor=WORKER,
    )
    _set_case(session, run_id, case_id, proposal=None, check_result=None, error=_NOT_REDUCED)


# Crash points


def _clear_crash_point(session: Session, *, name: str, case_id: str, system: str) -> bool:
    """Mark a crash point as used, and say whether it was armed."""
    columns = store.crash_points.c
    cleared = session.execute(
        sa.update(store.crash_points)
        .where(
            columns.name == name,
            columns.case_id == case_id,
            columns.system == system,
            columns.cleared_at.is_(None),
        )
        .values(cleared_at=clock_ms(None))
    )
    return cast("sa.CursorResult[Any]", cleared).rowcount > 0


def _crash() -> NoReturn:
    """End the process at once: no `finally`, no commit, nothing sent."""
    os._exit(CRASH_EXIT_CODE)


def _crash_if_armed(engine: sa.Engine, name: str, call: Call) -> None:
    """Crash if this point is armed for the call; that it was used is committed first."""
    if call.case_id is None:
        return
    columns = store.crash_points.c
    armed = sa.exists().where(columns.name == name, columns.cleared_at.is_(None))
    with store.read_session(engine) as session:
        if not session.scalar(sa.select(armed)):
            return
    with store.write_session(engine) as session:
        fires = _clear_crash_point(session, name=name, case_id=call.case_id, system=call.purpose)
    if fires:
        _crash()


# Model access


class RecordedModels(ModelAccess):
    """Model access whose attempts leave spans, and at which the crash points fire."""

    def __init__(
        self,
        engine: sa.Engine,
        telemetry: Telemetry,
        settings: Settings,
        *,
        recordings: Path | None = None,
        record: bool = False,
        replay_delay_seconds: float = 0,
        transport: httpx2.BaseTransport | None = None,
    ) -> None:
        """Take the keys and the budget from the worker's settings."""
        super().__init__(
            engine,
            budget=lambda: settings.budget_nusd,
            typesafe_api_key=settings.typesafe_api_key,
            openrouter_api_key=settings.openrouter_api_key,
            questions_nusd=settings.questions.budget_nusd,
            recordings=recordings,
            record=record,
            replay_delay_seconds=replay_delay_seconds,
            transport=transport,
            crash=partial(_crash_if_armed, engine),
        )
        self._app = engine
        self._telemetry = telemetry

    def ask_system1(
        self,
        call: Call,
        *,
        state: str | Mapping[str, Any] | Sequence[Any],
        questions: Mapping[str, Choice | Noul],
    ) -> System1Answer:
        """Ask Jev, and record the attempt whatever came of it."""
        with self._recorded(call, {"state": state, "questions": questions}):
            return super().ask_system1(call, state=state, questions=questions)

    def ask_system2(
        self,
        call: Call,
        *,
        messages: Sequence[Mapping[str, Any]],
        output_schema: type[BaseModel],
        tools: Sequence[Mapping[str, Any]] = (),
        allow_tools: bool = True,
    ) -> System2Answer:
        """Ask System 2, and record the attempt whatever came of it."""
        with self._recorded(call, messages):
            return super().ask_system2(
                call,
                messages=messages,
                output_schema=output_schema,
                tools=tools,
                allow_tools=allow_tools,
            )

    @contextmanager
    def _recorded(self, call: Call, prompt: object) -> Iterator[None]:
        """Emit the spans of the workflow's attempts that have none, after the call."""
        try:
            yield
            # The answer is saved with its attempt, and DBOS has no checkpoint of the step yet.
            _crash_if_armed(self._app, "after_save_before_checkpoint", call)
        finally:
            self._telemetry.record_attempts(self._app, workflow_id=call.workflow_id, prompt=prompt)


# What the steps give


class WorkerStopping(BaseException):
    """The worker stops: a workflow ends here, unfinished, and goes on at the next start.

    Not an `Exception`, so that neither DBOS nor a workflow takes it for the outcome of the work.
    """


class StepError(Exception):
    """Stands for an error that DBOS could not save and read again."""


@dataclass(frozen=True)
class _Job:
    """A case that is being investigated, with what its run was started with."""

    run_id: str
    case_id: str
    client_id: str | None
    snapshot: RunSnapshot
    arm: Arm
    repeat: int
    traceparent: str | None

    @property
    def workflow_id(self) -> str:
        """The ID of the case's workflow."""
        return case_workflow_id(self.run_id, self.case_id)

    @property
    def call(self) -> Call:
        """The call of every model step, which sets its own purpose and numbers."""
        return Call(
            workflow_id=self.workflow_id,
            purpose="system1",
            settings=self.snapshot,
            repeat=self.repeat,
            run_id=self.run_id,
            case_id=self.case_id,
            client_id=self.client_id,
        )


@dataclass(frozen=True)
class _Examined:
    """The case as the models see it, its facts, and why no model may see it, if so.

    DBOS saves this, so it must not have the names that the placeholders stand for.
    """

    case: RefundCase
    facts: Facts
    cause: str | None


@dataclass(frozen=True)
class _Tried[T]:
    """One attempt at a step: its result or its error, and how long it took."""

    result: T | None
    error: ModelError | None
    elapsed_ms: int


@dataclass(frozen=True)
class _Done[T]:
    """All attempts at a step, with the guardrails they met."""

    result: T | None
    error: ModelError | None
    elapsed_ms: int
    events: tuple[GuardrailEvent, ...]


@dataclass(frozen=True)
class _CarriedOut:
    """What a decision led to; `agreed` is `None` if nothing was proposed or it was refused."""

    traceparent: str | None
    repeat: int
    agreed: bool | None


@dataclass(frozen=True)
class _Reply:
    """What one request about a question led to: one of the first three."""

    answer: QuestionAnswer | None = None
    refusal: Refusal | None = None
    problem: store.QuestionProblem | None = None
    again: bool = False  # whether the same request may work


def _trace_id(traceparent: str) -> str:
    """The trace ID in a W3C `traceparent`."""
    return traceparent.split("-")[1]


def _describe(error: Exception) -> str:
    """What a person reads about an unexpected error."""
    if isinstance(error, ModelError | StepError):
        return str(error)
    return f"{type(error).__name__}: {error}"


@contextmanager
def _portable_errors() -> Iterator[None]:
    """Replace an error that does not survive pickling, with which DBOS saves it."""
    try:
        yield
    except Exception as error:
        try:
            pickle.loads(pickle.dumps(error))  # noqa: S301 - our own bytes
        except Exception:
            raise StepError(_describe(error)) from error
        raise


@contextmanager
def _quoting_nothing() -> Iterator[None]:
    """Replace every error by its type: DBOS saves errors, and one can quote a name."""
    problem: str | None = None
    try:
        yield
    except Exception as error:
        problem = type(error).__name__
    if problem is not None:  # raised out here, so that the error has no context
        raise StepError(f"a step of a question failed ({problem})")


def _after_commit(session: Session, action: Callable[[], object]) -> None:
    """Do something once the session's transaction is committed, and not if it is rolled back."""
    sa.event.listen(session, "after_commit", lambda _session: action(), once=True)


# The workflows


class Workflows:
    """The workflows, with what their steps need. One serves a whole worker."""

    def __init__(
        self,
        engine: sa.Engine,
        datasource: SQLAlchemyDatasource,
        models: ModelAccess,
        telemetry: Telemetry,
        *,
        cases: Sequence[RefundCase],
        detector: Detector,
        retry_seconds: float,
        settings: Settings | None = None,
    ) -> None:
        """Keep the parts; `register` makes them known to DBOS."""
        self._engine = engine
        self._datasource = datasource
        self._models = models
        self._telemetry = telemetry
        self._cases = {case.id: case for case in cases}
        self._detector = detector
        self._retry_seconds = retry_seconds
        self._settings = settings or Settings()  # for questions; a case has those of its run
        self._stopping = False
        self._running = 0
        self._changed = threading.Condition()

    def register(self) -> None:
        """Make the workflows known to DBOS; call before it is launched."""

        @DBOS.workflow(name=CASE_WORKFLOW, max_recovery_attempts=None)
        def investigate_case(run_id: str, case_id: str) -> None:
            with self._counted():
                self._investigate_case(run_id, case_id)

        @DBOS.workflow(name=DECISION_WORKFLOW, max_recovery_attempts=None)
        def carry_out_decision(review_item_id: str) -> None:
            with self._counted():
                self._carry_out_decision(review_item_id)

        @DBOS.workflow(name=QUESTION_WORKFLOW, max_recovery_attempts=None)
        def answer_question(question_id: str) -> None:
            with self._counted():
                self._answer_question(question_id)

    def stop(self, seconds: float) -> bool:
        """End every workflow at its next step; says whether all ended within that time."""
        with self._changed:
            self._stopping = True
            return self._changed.wait_for(lambda: self._running == 0, seconds)

    @contextmanager
    def _counted(self) -> Iterator[None]:
        """Count a workflow while it runs."""
        with self._changed:
            self._running += 1
        try:
            yield
        finally:
            with self._changed:
                self._running -= 1
                self._changed.notify_all()

    # Steps

    def _go_on(self) -> None:
        """Leave the workflow as it is if the worker stops."""
        if self._stopping:
            raise WorkerStopping

    def _step[T](self, name: str, action: Callable[[], T]) -> T:
        """Run an action as a step with a checkpoint."""

        def run() -> T:
            with _portable_errors():
                return action()

        self._go_on()
        return DBOS.run_step({"name": name}, run)

    def _transaction[T](self, name: str, action: Callable[[Session], T]) -> T:
        """Run an action as a step in one transaction with its checkpoint."""

        def run() -> T:
            with _portable_errors():
                return action(self._datasource.sql_session())

        self._go_on()
        return self._datasource.run_tx_step({"name": name}, run)

    def _score(self, trace: str | None, name: ScoreName, value: bool, repeat: int) -> None:
        """Record a score of the case's trace; recording it again changes nothing."""
        if trace is None:
            return
        record = partial(
            self._telemetry.record_score,
            trace_id=_trace_id(trace),
            name=name,
            value=value,
            repeat=repeat,
        )
        self._step(f"score_{name}", record)

    # A case

    def _investigate_case(self, run_id: str, case_id: str) -> None:
        """Take a case from `queued` to a person or to its end."""
        try:
            job = self._transaction("begin", partial(_begin, run_id=run_id, case_id=case_id))
            self._settle(job)
        except store.StateConflict:
            # The case is not ours any more, for example because it was cancelled.
            return
        except Exception as error:
            self._go_on()  # what fails while the worker stops says nothing about the case
            _log.warning("%s: %s", case_workflow_id(run_id, case_id), type(error).__name__)
            hand_over = partial(
                _hand_over, run_id=run_id, case_id=case_id, problem=_describe(error)
            )
            try:
                self._transaction("hand_over", hand_over)
            except store.StateConflict:
                return

    def _settle(self, job: _Job) -> None:
        """Follow section 3 until a person or nobody has to decide."""
        examined = self._transaction("examine", partial(self._examine, job=job))
        facts = examined.facts
        if facts.clear_match:
            return
        if examined.cause is not None:
            self._review(job, cause=examined.cause)
            return
        if job.arm == "system2":
            self._ask_system2(job, examined, s1=None, reasons=(), active_ms=0)
            return

        asked = self._attempts(
            job, "system1", partial(assess, self._models, job.call, case=examined.case, facts=facts)
        )
        if isinstance(asked.error, UnknownRequest):
            raise asked.error
        s1 = asked.result
        routed = route(facts, s1, thresholds=job.snapshot.thresholds, limits=job.snapshot.limits)
        save = partial(
            _save_progress,
            job=job,
            active_ms=asked.elapsed_ms,
            events=asked.events,
            s1=s1,
            reasons=routed.reasons,
        )
        self._transaction("save_system1", save)
        if job.arm == "system1":
            cause = "s1_unavailable" if s1 is None else "approval"
            self._review(job, cause=cause, reasons=routed.reasons, candidate_id=routed.candidate_id)
            return
        self._score(job.traceparent, "escalated", routed.action == "system2", job.repeat)
        if routed.action == "system2":
            self._ask_system2(
                job, examined, s1=s1, reasons=routed.reasons, active_ms=asked.elapsed_ms
            )
        elif routed.action == "close":
            self._close(job, routed.candidate_id)
        else:
            self._review(
                job, cause="approval", reasons=routed.reasons, candidate_id=routed.candidate_id
            )

    def _examine(self, session: Session, *, job: _Job) -> _Examined:
        """Reduce the case, compute the facts, and close a clear match.

        This is where a case enters the pipeline: no text of it goes on before the reduction.
        """
        case = self._cases.get(job.case_id)
        if case is None:
            raise store.NotFound(f"this worker does not have {job.case_id}")
        run_id, case_id = job.run_id, job.case_id
        if not store.runs_to_show(session, run_id=run_id):
            raise StepError(_NOT_REDUCED)
        # The limits are for what was written; placeholders can be longer.
        checked = check_input(case, limits=job.snapshot.limits)
        reduced = Reduced(checked.case, {})
        if job.snapshot.reduce_personal_data:
            reduced = _reduce(case, self._detector)
        facts = compute_facts(reduced.case)
        store.save_findings(session, run_id=run_id, case_id=case_id, facts=facts)
        _save_reduction(session, job, reduced)
        if facts.clear_match:
            store.close_without_person(
                session,
                run_id=run_id,
                case_id=case_id,
                state="closed_match",
                candidate_id=None,
                actor=WORKER,
            )
        else:
            _save_events(session, job, checked.events)
        return _Examined(reduced.case, facts, checked.cause)

    def _ask_system2(
        self,
        job: _Job,
        examined: _Examined,
        *,
        s1: S1Result | None,
        reasons: tuple[Reason, ...],
        active_ms: int,
    ) -> None:
        """Investigate step by step, saving each, and then close the case or ask a person."""
        case, facts = examined.case, examined.facts
        handoff = Handoff(
            case_id=job.case_id, facts=facts, notes=case.notes, s1=s1, reasons=reasons
        )
        state = start(
            handoff,
            case,
            settings=job.snapshot,
            active_ms=active_ms,
            use_jev=job.arm == "both",
        )
        if state.events:
            self._transaction("save_start", partial(_save_step, job=job, state=state))
        while (step := next_step(state)) is not None:
            action = partial(perform, self._models, job.call, state, case=case)
            done = self._attempts(job, step.kind, action)
            result = done.result if done.error is None else failed(done.error)
            if result is None:
                raise RuntimeError(f"the step {step.kind} gave nothing")
            before = len(state.events)
            state = advance(state, result, settings=job.snapshot, elapsed_ms=done.elapsed_ms)
            save = partial(_save_step, job=job, state=state, known_events=before, met=done.events)
            self._transaction(f"save_{step.kind}", save)
        self._conclude(job, facts, cast(Outcome, state.outcome))

    def _conclude(self, job: _Job, facts: Facts, outcome: Outcome) -> None:
        """Close the case if section 3, step 6 allows it, and otherwise ask a person."""
        proposal, check = outcome.proposal, outcome.check
        candidate_id = None if proposal is None else proposal.candidate_id
        if check is not None and check.status != "unavailable":
            self._score(job.traceparent, "check_passed", check.status == "passed", job.repeat)
        if (
            job.arm == "both"
            and outcome.cause is None
            and may_close(facts, candidate_id, outcome.reasons, check=check)
        ):
            self._close(job, candidate_id)
            return
        self._review(
            job,
            cause=outcome.cause or "approval",
            reasons=outcome.reasons,
            candidate_id=candidate_id,
            proposal=proposal,
            check=check,
            problem=outcome.detail,
        )

    def _close(self, job: _Job, candidate_id: str | None) -> None:
        """Close the case without a person."""

        def close(session: Session) -> None:
            store.close_without_person(
                session,
                run_id=job.run_id,
                case_id=job.case_id,
                state="closed_no_correction",
                candidate_id=candidate_id,
                actor=WORKER,
            )

        self._transaction("close", close)

    def _review(
        self,
        job: _Job,
        *,
        cause: str,
        reasons: tuple[Reason, ...] = (),
        candidate_id: str | None = None,
        proposal: Proposal | None = None,
        check: CheckResult | None = None,
        problem: str | None = None,
    ) -> None:
        """Give the case to a person."""

        def review(session: Session) -> None:
            store.send_to_review(
                session,
                run_id=job.run_id,
                case_id=job.case_id,
                cause=cause,
                reasons=reasons,
                proposed_candidate_id=candidate_id,
                proposal=proposal,
                check=check,
                actor=WORKER,
            )
            if problem is not None:
                _set_case(session, job.run_id, job.case_id, error=problem)

        self._transaction("review", review)

    # Attempts

    def _attempts[T](self, job: _Job, name: str, action: Callable[[], T]) -> _Done[T]:
        """Try a step until it works, cannot work, or has used up its attempts.

        Each attempt and each wait has a checkpoint, so a crash repeats only the last one.
        """
        limits = job.snapshot.limits
        wait = self._retry_seconds
        used, elapsed_ms = 0, 0
        events: list[GuardrailEvent] = []
        while True:
            tried = self._step(name, partial(self._attempt, job, name, action))
            error = tried.error
            if isinstance(error, ProviderPaused):
                events.append(
                    GuardrailEvent(
                        place="provider",
                        rule="provider_failures",
                        action="paused",
                        detail={"provider": error.provider, "limit": limits.provider_failures},
                    )
                )
                DBOS.sleep(error.retry_after_seconds + _PAUSE_MARGIN_SECONDS)
                continue
            used += 1
            elapsed_ms += tried.elapsed_ms
            if (
                isinstance(error, ProviderError)
                and error.status is None
                and tried.elapsed_ms >= limits.call_timeout_seconds * 1000
            ):
                events.append(
                    GuardrailEvent(
                        place="time",
                        rule="call_timeout_seconds",
                        action="stopped",
                        detail={
                            "elapsed_ms": tried.elapsed_ms,
                            "limit": limits.call_timeout_seconds,
                        },
                    )
                )
            if error is None or not error.retryable or used >= limits.model_attempts:
                return _Done(tried.result, error, elapsed_ms, tuple(events))
            DBOS.sleep(wait)
            wait *= 2

    def _attempt[T](self, job: _Job, name: str, action: Callable[[], T]) -> _Tried[T]:
        """Try a step once, unless the case is no longer under investigation."""
        with store.read_session(self._engine) as session:
            _require_investigating(session, job)
        began = time.perf_counter()
        result: T | None = None
        error: ModelError | None = None
        try:
            with _case_span(job, name):
                result = action()
        except ModelError as raised:
            error = raised
        return _Tried(result, error, round((time.perf_counter() - began) * 1000))

    # A decision

    def _carry_out_decision(self, review_item_id: str) -> None:
        """Post or close as a person decided, or give the case back with the reason."""
        try:
            done = self._transaction("post", partial(_post, review_item_id=review_item_id))
        except Exception as error:
            self._go_on()
            _log.warning("%s: %s", decision_workflow_id(review_item_id), type(error).__name__)
            give_back = partial(_give_back, review_item_id=review_item_id, problem=_describe(error))
            self._transaction("give_back", give_back)
            return
        if done.agreed is not None:
            self._score(done.traceparent, "person_agreed", done.agreed, done.repeat)

    # A question about a case

    def _answer_question(self, question_id: str) -> None:
        """Take a question from `queued` to an answer or to the reason why there is none."""
        try:
            prompt = self._transaction(
                "prepare_question", partial(self._prepare, question_id=question_id)
            )
            if prompt is None:
                return
            reply = self._ask_until_good(question_id, prompt)
            save = partial(self._save_reply, question_id=question_id, reply=reply)
            self._transaction("save_answer", save)
        except Exception as error:
            self._go_on()  # what fails while the worker stops says nothing about the question
            _log.warning("%s: %s", question_workflow_id(question_id), type(error).__name__)
            give_up = partial(
                self._save_reply, question_id=question_id, reply=_Reply(problem="internal")
            )
            self._transaction("give_up", give_up)

    def _prepare(self, session: Session, *, question_id: str) -> QuestionPrompt | None:
        """The prompt about the case as it is now; `None` if the question has ended or ends here.

        DBOS saves the prompt, so it must not have the names that the placeholders stand for.
        """
        with _quoting_nothing():
            asked = store.load_waiting_question(session, question_id=question_id)
            if asked is None:
                return None
            problem = self._cannot_ask(session, question_id, asked)
            if problem is None:
                try:
                    prompt, names = read_prompt(
                        session,
                        asked,
                        self._cases[asked.case_id],
                        snapshot=store.load_snapshot(session, run_id=asked.run_id),
                        detector=self._detector,
                    )
                except DetectorFailed:
                    problem = "detector"
                else:
                    store.save_question_names(session, question_id=question_id, names=names)
                    return prompt
            store.save_failure(session, question_id=question_id, problem=problem)
        return None

    def _cannot_ask(
        self, session: Session, question_id: str, asked: store.WaitingQuestion
    ) -> store.QuestionProblem | None:
        """Why no model may or can be asked, before any text is looked at."""
        ended = self._cannot_go_on(session, question_id)
        if ended in ("expired", "replay"):
            return ended
        if not store.runs_to_show(session, run_id=asked.run_id):
            return "not_shown_to_models"
        case = self._cases.get(asked.case_id)
        if case is None:
            return "unknown_case"
        limits = store.load_snapshot(session, run_id=asked.run_id).limits
        if check_input(case, limits=limits).cause is not None:
            return "input_limit"
        return ended

    def _cannot_go_on(
        self, session: Session, question_id: str
    ) -> Literal["expired", "replay", "no_key"] | None:
        """Why this worker cannot ask now, which can change between two steps."""
        limits = self._settings.questions
        if not store.question_is_open(session, question_id=question_id, limits=limits):
            return "expired"
        if self._settings.model_mode == "replay":
            return "replay"
        return None if self._models.can_ask_system2 else "no_key"

    def _ask_until_good(self, question_id: str, prompt: QuestionPrompt) -> _Reply:
        """Ask, and once more if code refuses the answer. Each request has a checkpoint."""
        refusal: Refusal | None = None
        for output_try in range(_QUESTION_TRIES):
            ask = partial(
                self._ask_once, question_id, prompt, refusal=refusal, output_try=output_try
            )
            reply = self._step("ask_question", ask)
            for _ in range(1, _QUESTION_TRIES):
                if not reply.again:
                    break
                DBOS.sleep(self._retry_seconds)
                reply = self._step("ask_question", ask)
            if reply.refusal is None:
                return reply
            refusal = reply.refusal
        return _Reply(problem="no_reliable_answer")

    def _ask_once(
        self,
        question_id: str,
        prompt: QuestionPrompt,
        *,
        refusal: Refusal | None,
        output_try: int,
    ) -> _Reply:
        """Send one request and check its answer. It names no run and no case (D-13)."""
        with store.read_session(self._engine) as session:
            problem = self._cannot_go_on(session, question_id)
        if problem is not None:
            return _Reply(problem=problem)
        call = Call(
            workflow_id=question_workflow_id(question_id),
            purpose=QUESTION,
            settings=question_settings(self._settings.snapshot()),
            output_try=output_try,
        )
        sent = messages(prompt) if refusal is None else retry_messages(prompt, refusal)
        try:
            answered = self._models.ask_system2(call, messages=sent, output_schema=QuestionAnswer)
        except InvalidOutput as error:
            return _Reply(refusal=unusable(error.reason, error.message))
        except RequestTooLarge:
            return _Reply(problem="too_large")
        except LimitExceeded:
            return _Reply(problem="budget")
        except ProviderPaused:
            return _Reply(problem="provider")
        except ProviderError as error:
            return _Reply(problem="provider", again=error.retryable)
        answer = cast(QuestionAnswer, answered.output)
        reason = answer_problem(answer, prompt)
        if reason is None:
            return _Reply(answer=answer)
        return _Reply(refusal=Refusal(answered.message["content"], reason))

    def _save_reply(self, session: Session, *, question_id: str, reply: _Reply) -> None:
        """End the question with its answer or its problem."""
        with _quoting_nothing():
            if reply.answer is None:
                problem = reply.problem or "internal"
                store.save_failure(session, question_id=question_id, problem=problem)
                return
            store.save_answer(
                session,
                question_id=question_id,
                kind=reply.answer.kind,
                answer=reply.answer.text,
                sources=reply.answer.sources,
                limits=self._settings.questions,
            )


# Transactions on a case


def _begin(session: Session, *, run_id: str, case_id: str) -> _Job:
    """Start on a queued case, and read what its run was started with."""
    store.start_investigating(session, run_id=run_id, case_id=case_id, actor=WORKER)
    columns = store.runs.c
    query = sa.select(columns.client_id, columns.arm, columns.repeat).where(columns.id == run_id)
    run = session.execute(query).one()
    return _Job(
        run_id=run_id,
        case_id=case_id,
        client_id=run.client_id,
        snapshot=store.load_snapshot(session, run_id=run_id),
        arm=run.arm or "both",
        repeat=run.repeat or 0,
        traceparent=_traceparent(session, run_id, case_id),
    )


def _traceparent(session: Session, run_id: str, case_id: str) -> str | None:
    """The case's trace, which begins here if nobody traced its start."""
    saved = _case_row(session, run_id, case_id)["traceparent"]
    if saved is not None:
        return str(saved)
    with (
        bind(run_id=run_id, case_id=case_id, workflow_id=case_workflow_id(run_id, case_id)),
        tracing.span("case.start", link=""),
    ):
        return save_traceparent(session, run_id=run_id, case_id=case_id)


def _case_row(session: Session, run_id: str, case_id: str) -> sa.RowMapping:
    """The row of a case that exists."""
    columns = store.cases.c
    query = sa.select(store.cases).where(columns.run_id == run_id, columns.case_id == case_id)
    return session.execute(query).mappings().one()


def _set_case(session: Session, run_id: str, case_id: str, **values: object) -> None:
    """Set columns of a case that the store has no function for."""
    columns = store.cases.c
    session.execute(
        sa.update(store.cases)
        .where(columns.run_id == run_id, columns.case_id == case_id)
        .values(values)
    )


def _reduce(case: RefundCase, detector: Detector) -> Reduced:
    """Reduce a case. Whatever goes wrong is `DetectorFailed`, as any other error can quote it."""
    reduced: Reduced | None = None
    with suppress(Exception):
        reduced = reduce_case(case, detector)
    if reduced is None:  # raised out here, so that the error has no context
        raise DetectorFailed
    return reduced


def _save_reduction(session: Session, job: _Job, reduced: Reduced) -> None:
    """Save the reduced case and the names, without an error that has the names in it."""
    problem: str | None = None
    try:
        store.save_reduction(
            session,
            run_id=job.run_id,
            case_id=job.case_id,
            reduced_case=reduced.case.model_dump(mode="json"),
            names=reduced.names,
        )
    except Exception as error:
        problem = type(error).__name__
    if problem is not None:  # DBOS saves errors, and those of SQLAlchemy keep the row's values
        raise StepError(f"the reduced case could not be saved ({problem})")


def _require_investigating(session: Session, job: _Job) -> None:
    """Raise `StateConflict` once somebody has taken the case away."""
    state = str(_case_row(session, job.run_id, job.case_id)["state"])
    if state != "investigating":
        raise store.StateConflict(f"{job.workflow_id} is {state}", state)


def _save_progress(
    session: Session,
    *,
    job: _Job,
    active_ms: int,
    events: Sequence[GuardrailEvent],
    s1: S1Result | None = None,
    reasons: tuple[Reason, ...] = (),
    proposal: Proposal | None = None,
    check: CheckResult | None = None,
) -> None:
    """Save what a step found, the active time and its guardrails."""
    store.save_findings(
        session,
        run_id=job.run_id,
        case_id=job.case_id,
        s1=s1,
        reasons=reasons,
        proposal=proposal,
        check=check,
    )
    _set_case(session, job.run_id, job.case_id, active_ms=active_ms)
    if proposal is not None and check is None:
        # The check of an earlier proposal says nothing about this one.
        _set_case(session, job.run_id, job.case_id, check_result=None)
    _save_events(session, job, events)


def _save_step(
    session: Session,
    *,
    job: _Job,
    state: Conversation,
    known_events: int = 0,
    met: tuple[GuardrailEvent, ...] = (),
) -> None:
    """Save the investigation after a step; `met` are the guardrails its attempts met."""
    _save_progress(
        session,
        job=job,
        active_ms=state.active_ms,
        events=(*met, *state.events[known_events:]),
        reasons=state.reasons,
        proposal=state.proposal,
        check=state.check,
    )


def _save_events(session: Session, job: _Job, events: Sequence[GuardrailEvent]) -> None:
    """Write a row for each guardrail that tripped, and its span once the row is committed."""
    for event in events:
        session.execute(
            sa.insert(store.guardrail_events).values(
                run_id=job.run_id,
                case_id=job.case_id,
                place=event.place,
                rule=event.rule,
                action=event.action,
                detail=event.detail,
                created_at=clock_ms(None),
            )
        )

    def emit() -> None:
        for event in events:
            named = {"place": event.place, "rule": event.rule, "action": event.action}
            with _case_span(job, "guardrail", {**event.detail, **named}):
                pass

    if events:
        _after_commit(session, emit)


@contextmanager
def _case_span(
    job: _Job, name: str, attributes: Mapping[str, str | int] | None = None
) -> Iterator[None]:
    """A span in the case's trace."""
    system = {"ask": "system2", "tool": "system2", "guardrail": None}.get(name, "system1")
    with (
        bind(run_id=job.run_id, case_id=job.case_id, system=system, workflow_id=job.workflow_id),
        tracing.span(name, attributes, parent=job.traceparent),
    ):
        yield


def _hand_over(session: Session, *, run_id: str, case_id: str, problem: str) -> None:
    """Give a case to a person after an unexpected error, with what was saved before it."""
    if _case_row(session, run_id, case_id)["state"] == "queued":
        store.start_investigating(session, run_id=run_id, case_id=case_id, actor=WORKER)
    case = _case_row(session, run_id, case_id)
    proposal = None if case["proposal"] is None else Proposal.model_validate(case["proposal"])
    check = case["check_result"]
    store.send_to_review(
        session,
        run_id=run_id,
        case_id=case_id,
        cause="workflow_error",
        reasons=case["reasons"] or (),
        proposed_candidate_id=None if proposal is None else proposal.candidate_id,
        proposal=proposal,
        check=None if check is None else CheckResult.model_validate(check),
        actor=WORKER,
    )
    _set_case(session, run_id, case_id, error=problem)


# Transactions on a decision


def _decided(session: Session, review_item_id: str) -> sa.RowMapping:
    """A decision with its item, case and run."""
    items, cases, runs, decisions = store.review_items, store.cases, store.runs, store.decisions
    query = (
        sa.select(
            items.c.run_id,
            items.c.case_id,
            items.c.proposed_candidate_id,
            cases.c.traceparent,
            runs.c.repeat,
            decisions.c.kind,
            decisions.c.decided_by,
        )
        .join(decisions, decisions.c.review_item_id == items.c.id)
        .join(cases, sa.and_(cases.c.run_id == items.c.run_id, cases.c.case_id == items.c.case_id))
        .join(runs, runs.c.id == items.c.run_id)
        .where(items.c.id == review_item_id)
    )
    row = session.execute(query).mappings().first()
    if row is None:
        raise store.NotFound(f"no decision on review item {review_item_id}")
    return row


def _post(session: Session, *, review_item_id: str) -> _CarriedOut:
    """Check every permission again and carry the decision out, or void it.

    The transaction holds the write lock from its start, so nothing it has checked can change
    before it is committed.
    """
    found = _decided(session, review_item_id)
    run_id, case_id = str(found["run_id"]), str(found["case_id"])
    decided_by = str(found["decided_by"])
    refused: str | None = None
    with (
        bind(run_id=run_id, case_id=case_id, workflow_id=decision_workflow_id(review_item_id)),
        tracing.span("case.post", {"actor": decided_by}, parent=found["traceparent"]) as span,
    ):
        try:
            require_decision(session, actor=decided_by, review_item_id=review_item_id)
            limits = store.load_snapshot(session, run_id=run_id).limits
            state = store.finish_decision(
                session,
                review_item_id=review_item_id,
                limit_cents=limits.book_limit_cents,
                actor=WORKER,
            )
        except PermissionDenied as error:
            refused = error.code
        except store.BookLimitExceeded:
            refused = "book_limit"
        if refused is not None:
            _void(session, review_item_id, refused)
        span.set_attribute("outcome", refused or state)
    if refused is None and state == "posted":
        armed = _clear_crash_point(
            session, name=LEDGER_CRASH_POINT, case_id=case_id, system=POSTING
        )
        if armed:
            _after_commit(session, _crash)
    agreed: bool | None = None
    if refused is None and found["proposed_candidate_id"] is not None:
        agreed = found["kind"] == "approve"
    return _CarriedOut(found["traceparent"], found["repeat"] or 0, agreed)


def _void(session: Session, review_item_id: str, reason: str) -> None:
    """Refuse the decision, open a new review item, and audit why."""
    store.void_decision(session, review_item_id=review_item_id, reason=reason, actor=WORKER)
    store.write_audit(
        session,
        actor=WORKER,
        action="decision.void",
        target=decision_workflow_id(review_item_id),
        detail={"reason": reason},
    )


def _give_back(session: Session, *, review_item_id: str, problem: str) -> None:
    """Void a decision that failed unexpectedly, and save the error on the case."""
    found = _decided(session, review_item_id)
    _void(session, review_item_id, "workflow_error")
    _set_case(session, str(found["run_id"]), str(found["case_id"]), error=problem)
