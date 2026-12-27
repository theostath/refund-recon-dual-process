"""A live run of the evaluation, which spends real money.

`run_live` is the only way to a model call, and it does nothing before `approve` has checked
everything that must hold. Whatever ends it, the same command goes on: a finished case-run is never
asked about again.
"""

import logging
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass
from decimal import Decimal
from functools import cached_property
from pathlib import Path
from typing import Any

import sqlalchemy as sa

from recon import store, worker
from recon._providers import stripped_key, usable_key
from recon.config import RunSnapshot, Settings
from recon.evaluate import BASELINE_QUESTION, outcomes, truth_of
from recon.evaluation_base import (
    BASELINE,
    DEVELOPMENT_NUSD,
    DOLLAR,
    START,
    EvaluationError,
    Left,
    SplitName,
    allowance_nusd,
    baseline_workflow_id,
    differences_text,
    dollars,
    estimate_nusd,
    evaluation_settings,
    find_left,
    is_committed,
    largest_reserve_nusd,
    manifest_differences,
    read_manifest,
    reading,
    spent,
    spent_everywhere,
)
from recon.facts import RefundCase
from recon.generate import load_cases
from recon.models import Call, ModelAccess, ModelError, ProviderPaused
from recon.privacy import Detector, Reduced, load_detector, reduce_case
from recon.service import Service
from recon.telemetry import start_telemetry
from recon.worker import (
    WorkerRunning,
    _only_worker,
    _stop_on_signals,
    run_worker,
    running_worker,
)
from recon.workflows import RecordedModels

_ACTOR = "cli:local"
_OPEN = ("queued", "investigating")
_QUESTIONS_AT_ONCE = 10
_POLL_SECONDS = 0.2
_PROGRESS_SECONDS = 15
_FINISH_SECONDS = 2  # for the baseline's open calls after Ctrl+C
_STOP_SECONDS = 60  # a worker stops within 5, but one that is still starting takes longer


@dataclass(frozen=True)
class Request:
    """What was asked for on the command line."""

    split: SplitName
    arms: tuple[str, ...]
    repeats: int
    first_cases: int | None  # `None`: every case of the split
    snapshot: RunSnapshot
    manifest: dict[str, Any]  # of the settings and files as they are now
    manifest_hash: str
    manifest_file: Path
    data_dir: Path
    max_nusd: int | None  # `None`: not live

    @cached_property
    def split_cases(self) -> tuple[RefundCase, ...]:
        """Every case of the split by ID, read only once the manifest has been checked."""
        return tuple(sorted(load_cases(self.split, self.data_dir), key=lambda case: case.id))

    @property
    def cases(self) -> tuple[RefundCase, ...]:
        """The cases that were asked for."""
        return self.split_cases[: self.first_cases]


@dataclass(frozen=True)
class Offer:
    """What is left to do, what it will cost, and what may be spent on it."""

    left: Left
    estimate_nusd: int | None
    room_nusd: int | None  # for the calls that run at once; `None`: nobody knows yet
    allowance_nusd: int
    budget_left_nusd: int  # the allowance if --max-usd were no limit
    spent_here_nusd: int  # in the evaluation's own database

    @property
    def needed_nusd(self) -> int:
        """What the allowance must cover. Something, if all of it is unknown."""
        if not self.left.counts:
            return 0
        return max(1, (self.estimate_nusd or 0) + (self.room_nusd or 0))

    @property
    def least_max_usd(self) -> str:
        """The least maximum that would do, rounded up so that it works when it is typed."""
        micros = -(-self.needed_nusd // 1_000)
        return f"{Decimal(micros) / 1_000_000:.6f}"


@dataclass(frozen=True)
class Ended:
    """How a live run ended."""

    left: Left
    interrupted: bool


# Before anything is spent


def _left(request: Request, session: sa.orm.Session | None) -> Left:
    """What the request still has to do."""
    return find_left(
        session,
        split=request.split,
        manifest_hash=request.manifest_hash,
        case_ids=tuple(case.id for case in request.cases),
        arms=request.arms,
        repeats=request.repeats,
    )


def offer(request: Request, settings: Settings) -> Offer:
    """Work out the cost of a request. It only reads."""
    system2 = request.snapshot.system2
    with reading(evaluation_settings(settings).app_db_path) as session:
        left = _left(request, session)
        estimate = None if left.counts else 0
        here, reserve = 0, None
        if session is not None:
            estimate = estimate_nusd(
                session, counts=left.counts, model=system2.model, effort=system2.effort
            )
            here = spent(session).nusd
            reserve = largest_reserve_nusd(session, system2.model)
    total, on_test = spent_everywhere(settings.data_dir)
    budget_left = allowance_nusd(
        request.split,
        budget_nusd=settings.budget_nusd,
        max_nusd=settings.budget_nusd,
        spent_nusd=total.nusd,
        spent_on_test_nusd=on_test,
    )
    limit = request.max_nusd
    return Offer(
        left=left,
        estimate_nusd=estimate,
        # Each call holds its reserve while it runs. One that finds no room makes its case-run
        # invalid, and then the calls before it are paid for again.
        room_nusd=None if reserve is None else worker._CASES_AT_ONCE * reserve,
        allowance_nusd=budget_left if limit is None else min(budget_left, limit),
        budget_left_nusd=budget_left,
        spent_here_nusd=here,
    )


def _check_manifest(request: Request) -> None:
    """Refuse the test split unless a committed manifest matches (section 10, "Freeze")."""
    if not request.manifest_file.exists():
        raise EvaluationError("the test split needs a manifest; `recon eval freeze` writes it")
    saved = read_manifest(request.manifest_file)
    if saved is None:
        raise EvaluationError("the manifest is damaged and cannot be read")
    if found := manifest_differences(saved, request.manifest):
        raise EvaluationError(f"the manifest does not match: {differences_text(found)}")
    if not is_committed(request.manifest_file):
        raise EvaluationError("the manifest must be committed as it is before the test split runs")


def approve(request: Request, settings: Settings) -> Offer:
    """Everything that must hold before a live call, or `EvaluationError` with the reason.

    It only reads, so that a refusal changes nothing.
    """
    if request.max_nusd is None or request.max_nusd <= 0:
        raise EvaluationError("real calls need --live and --max-usd")
    if settings.model_mode != "live" or request.snapshot.mode != "live":
        raise EvaluationError("MODEL_MODE is replay, and --live asks the real models")
    keys = {
        "TYPESAFE_API_KEY": stripped_key(settings.typesafe_api_key),
        "OPENROUTER_API_KEY": stripped_key(settings.openrouter_api_key),
    }
    missing = [name for name, key in keys.items() if key is None or not usable_key(key)]
    if missing:
        raise EvaluationError(
            f"--live needs a usable {' and '.join(missing)}, in the environment or in .env"
        )
    if request.split == "test":
        if not request.snapshot.reduce_personal_data:
            raise EvaluationError("the test split never runs with personal data left in the texts")
        _check_manifest(request)
    if {case.id for case in request.split_cases} - truth_of(request.split, request.data_dir).keys():
        raise EvaluationError("the data does not say what is true of every case")

    found = offer(request, settings)
    if found.estimate_nusd is None and request.split == "test":
        raise EvaluationError(
            "the test split needs an estimate, and there is none: run development first, with "
            "every arm, this model and this effort"
        )
    if found.needed_nusd > found.allowance_nusd:
        raise EvaluationError(_too_little(found, request, settings))
    return found


def _too_little(found: Offer, request: Request, settings: Settings) -> str:
    """Why the money does not do, and the least maximum that would."""
    estimate = "unknown" if found.estimate_nusd is None else dollars(found.estimate_nusd)
    text = f"the estimate is {estimate}"
    if found.room_nusd:
        text += f", the calls that run at once need room for {dollars(found.room_nusd)} more"
    text += f", and this command may spend {dollars(found.allowance_nusd)}; "
    if found.needed_nusd <= found.budget_left_nusd:
        return f"{text}the least that would do is --max-usd {found.least_max_usd}"
    text += f"no --max-usd would do, as {dollars(found.budget_left_nusd)} is left of the budget of "
    text += dollars(settings.budget_nusd)
    if request.split == "development":
        text += f" and the {dollars(DEVELOPMENT_NUSD)} for development"
    return text


# Running


def run_live(request: Request, settings: Settings, *, say: Callable[[str], None]) -> Ended:
    """Do what is left of an evaluation, in this process, and score what has ended.

    Ctrl+C stops it within seconds. A model call that does not answer keeps its thread, so the
    program must then end itself with `os._exit`. Raises `DetectorFailed` before anything is asked
    if personal data cannot be found.
    """
    approve(request, settings)
    detector = load_detector()
    ours = evaluation_settings(settings)
    try:
        if running_worker(ours) is not None:  # before the lock below makes its file
            raise WorkerRunning
        # A second command would start the same cases. Its lock is that of a worker, in a folder
        # of its own, because the real worker takes the other one later.
        with _only_worker(ours.model_copy(update={"data_dir": ours.data_dir / "command"})):
            if running_worker(ours) is not None:
                raise WorkerRunning
            # Again, since another command may have ended just now.
            return _run(request, ours, approve(request, settings), detector, say)
    except WorkerRunning:
        raise EvaluationError("another evaluation or worker is running on this folder") from None


def _run(
    request: Request,
    settings: Settings,
    approved: Offer,
    detector: Detector,
    say: Callable[[str], None],
) -> Ended:
    """Start what is left, wait for it, and score it; `settings` have the evaluation's folder."""
    # The worker counts what is in its own database only.
    ceiling = approved.spent_here_nusd + approved.allowance_nusd
    settings = settings.model_copy(update={"budget_usd": Decimal(ceiling) / DOLLAR})
    # Warnings can name a case. The report and the last line say what went wrong.
    for name in (None, "dbos"):
        logging.getLogger(name).addHandler(logging.NullHandler())
    logging.getLogger("dbos").propagate = False

    stop = threading.Event()
    service = Service(settings, cases=request.cases)
    engine = store.make_engine(settings.app_db_path)
    try:
        with _stop_on_signals(stop):
            _begin(request, engine)
            _start_runs(request, service, engine, approved.left, stop)
            if approved.left.baseline and not stop.is_set():
                say(f"Asking the baseline about {len(approved.left.baseline)} cases.")
                _ask_baseline(request, settings, engine, detector, approved.left.baseline, stop)
            if _count_open(engine) and not stop.is_set():
                _work(request, settings, engine, detector, stop, say)
            interrupted = stop.is_set()
            with store.read_session(engine) as session:
                ended = Ended(_left(request, session), interrupted)
            if not interrupted or not ended.left.counts:
                _score(request, settings, engine)
            return ended
    finally:
        service.close()
        engine.dispose()


def _begin(request: Request, engine: sa.Engine) -> None:
    """Log the start, and give up what other evaluations have left open.

    A worker takes up every open case, so an earlier evaluation, whose settings or prompts are
    others, would be paid for from this command's money. Its cases run again if anyone asks.
    """
    cases, runs = store.cases.c, store.runs.c
    others = (
        sa.select(cases.run_id, cases.case_id)
        .join(store.runs, runs.id == cases.run_id)
        .where(
            cases.state.in_(_OPEN),
            sa.or_(
                runs.manifest_hash.is_distinct_from(request.manifest_hash),
                runs.split.is_distinct_from(request.split),
            ),
        )
    )
    with store.write_session(engine) as session:
        store.write_audit(
            session,
            actor=_ACTOR,
            action=START,
            target=request.manifest_hash,
            detail={
                "split": request.split,
                "arms": list(request.arms),
                "repeats": request.repeats,
                "cases": len(request.cases),
                "max_nusd": request.max_nusd,
                # Also tells a later worker that the baseline of this evaluation got no names.
                "reduce_personal_data": request.snapshot.reduce_personal_data,
            },
        )
        for run_id, case_id in session.execute(others).tuples().all():
            store.cancel_case(session, run_id=run_id, case_id=case_id, actor=_ACTOR)


def _start_runs(
    request: Request, service: Service, engine: sa.Engine, left: Left, stop: threading.Event
) -> None:
    """Save a run for each arm and repeat, in a book of its own; the worker finds them."""
    for (arm, repeat), case_ids in left.new.items():
        if stop.is_set():
            return
        with store.write_session(engine) as session:
            book_id = store.open_book(session, actor=_ACTOR)
        service.start_evaluation(
            case_ids=case_ids,
            snapshot=request.snapshot,
            book_id=book_id,
            arm=arm,
            repeat=repeat,
            split=request.split,
            manifest_hash=request.manifest_hash,
        )


def ask_notes_only(models: ModelAccess, call: Call, *, reduced: Reduced) -> None:
    """Ask Jev about a case with the notes alone. The answer is saved with the attempt."""
    models.ask_system1(
        call,
        state={"untrusted_notes": [note.text for note in reduced.case.notes]},
        questions={"type": BASELINE_QUESTION},
    )


def _ask_baseline(
    request: Request,
    settings: Settings,
    engine: sa.Engine,
    detector: Detector,
    case_ids: tuple[str, ...],
    stop: threading.Event,
) -> None:
    """Ask the baseline about each case, which is always reduced, whatever the snapshot says.

    What fails is left for the next command.
    """
    cases = {case.id: case for case in request.cases}
    limits = request.snapshot.limits
    down = threading.Event()  # one case used up its attempts, so the others would as well

    def ask(models: RecordedModels, case: RefundCase) -> None:
        call = Call(
            workflow_id=baseline_workflow_id(request.manifest_hash, case.id),
            purpose=BASELINE,
            settings=request.snapshot,
            case_id=case.id,
        )
        reduced = reduce_case(case, detector)
        for attempt in range(limits.model_attempts):
            if stop.is_set() or down.is_set():
                return
            try:
                ask_notes_only(models, call, reduced=reduced)
            except ModelError as error:
                if not error.retryable:
                    return
                pause = 2.0**attempt
                if isinstance(error, ProviderPaused):
                    pause = error.retry_after_seconds
                stop.wait(pause)
            else:
                return
        down.set()

    telemetry = start_telemetry(settings)
    models = RecordedModels(engine, telemetry, settings)
    pool = ThreadPoolExecutor(_QUESTIONS_AT_ONCE)
    try:
        futures = [pool.submit(ask, models, cases[i]) for i in case_ids]
        # In short waits, because on Windows a signal does not end a wait.
        while not stop.is_set() and wait(futures, _POLL_SECONDS).not_done:
            pass
        for future in wait(futures, _FINISH_SECONDS).done:
            future.result()
    finally:
        # A call that is still open keeps its reserve, as after a crash.
        pool.shutdown(wait=False, cancel_futures=True)
        models.close()
        telemetry.close()


def _count_open(engine: sa.Engine) -> int:
    """How many cases are not finished."""
    query = sa.select(sa.func.count()).where(store.cases.c.state.in_(_OPEN))
    with store.read_session(engine) as session:
        return session.execute(query).scalar_one()


def _work(
    request: Request,
    settings: Settings,
    engine: sa.Engine,
    detector: Detector,
    stop: threading.Event,
    say: Callable[[str], None],
) -> None:
    """Run a worker in a thread until no case is open. `stop` is then set only by a signal."""
    ended = threading.Event()
    failures: list[Exception] = []

    def work() -> None:
        try:
            # All cases, because a worker goes on with whatever is open.
            run_worker(settings, detector=detector, cases=request.split_cases, stop=ended)
        except Exception as error:
            failures.append(error)

    thread = threading.Thread(target=work, name="evaluation-worker", daemon=True)
    thread.start()
    before = _count_open(engine)
    say(f"Working on {before} case-runs. Ctrl+C stops; the same command then goes on.")
    said, due = before, time.monotonic() + _PROGRESS_SECONDS
    try:
        while thread.is_alive() and not stop.is_set() and (left := _count_open(engine)):
            if time.monotonic() >= due:
                if left != said:
                    say(f"{before - left} of {before} case-runs have ended.")
                said, due = left, time.monotonic() + _PROGRESS_SECONDS
            stop.wait(_POLL_SECONDS)
        by_itself = not thread.is_alive()
    finally:
        ended.set()
        thread.join(_STOP_SECONDS)
    if failures and isinstance(failures[0], WorkerRunning):
        raise failures[0]
    if failures or by_itself:
        kind = f" ({type(failures[0]).__name__})" if failures else ""
        raise EvaluationError(f"the worker ended by itself{kind}; the same command goes on")
    if thread.is_alive():
        raise EvaluationError("the worker did not stop in time; the same command goes on")


def _score(request: Request, settings: Settings, engine: sa.Engine) -> None:
    """Give each case-run that has ended its `outcome`. All model calls are over by now."""
    with store.read_session(engine) as session:
        found = outcomes(
            session,
            split=request.split,
            manifest_hash=request.manifest_hash,
            data_dir=request.data_dir,
        )
    telemetry = start_telemetry(settings)
    try:
        for trace_id, repeat, label in found:
            telemetry.record_score(trace_id=trace_id, name="outcome", value=label, repeat=repeat)
    finally:
        telemetry.close()
