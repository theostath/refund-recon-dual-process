"""The worker process: one for a data folder, it runs the workflows until it is told to stop."""

import os
import signal
import sqlite3
import sys
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import closing, contextmanager
from pathlib import Path
from types import FrameType

import httpx2
from dbos import DBOS, DBOSConfig, SQLAlchemyDatasource
from opentelemetry import trace

from recon import store
from recon.config import Settings
from recon.facts import RefundCase
from recon.generate import load_served
from recon.outbox import Sender, make_sender
from recon.privacy import Detector, load_detector
from recon.telemetry import start_telemetry
from recon.workflows import (
    APPLICATION,
    APPLICATION_VERSION,
    CASE_QUEUE,
    DECISION_QUEUE,
    QUESTION_QUEUE,
    RecordedModels,
    Workflows,
    WorkQueue,
    dbos_url,
    stop_old_work,
)

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl

_EXECUTOR = "worker"  # fixed, so that the next worker takes over what this one leaves
_CASES_AT_ONCE = 10
_DECISIONS_AT_ONCE = 4
_QUESTIONS_AT_ONCE = 2
_POLL_SECONDS = 0.2

_LOCK_SECONDS = 1.0
_LOCK_OFFSET = 1024  # Windows lets nobody read a locked byte, so it is not one of the process ID's
_PROBES = 5
_PROBE_SECONDS = 0.02

# Together less than the 5 seconds in which a worker stops.
_FINISH_SECONDS = 1.5
_SHUTDOWN_SECONDS = 2.0
_SENDER_SECONDS = 0.5


class WorkerRunning(Exception):
    """Another worker has this data folder."""


# One worker for a data folder


def _lock_path(settings: Settings) -> Path:
    """The file that the running worker holds locked."""
    return settings.data_dir / "worker.lock"


def _try_lock(file: int) -> bool:
    """Take the lock if it is free; the system gives it back when the process ends."""
    try:
        if sys.platform == "win32":
            os.lseek(file, _LOCK_OFFSET, os.SEEK_SET)
            msvcrt.locking(file, msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    return True


def _unlock(file: int) -> None:
    """Give the lock back."""
    if sys.platform == "win32":
        os.lseek(file, _LOCK_OFFSET, os.SEEK_SET)
        msvcrt.locking(file, msvcrt.LK_UNLCK, 1)
    else:
        fcntl.flock(file, fcntl.LOCK_UN)


@contextmanager
def _only_worker(settings: Settings) -> Iterator[None]:
    """Hold the lock of the data folder, or raise `WorkerRunning` after about a second."""
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    file = os.open(_lock_path(settings), os.O_RDWR | os.O_CREAT)
    try:
        deadline = time.monotonic() + _LOCK_SECONDS
        while not _try_lock(file):
            if time.monotonic() >= deadline:
                raise WorkerRunning("a worker is already running on this data folder")
            time.sleep(_PROBE_SECONDS)
        try:
            os.ftruncate(file, 0)
            os.lseek(file, 0, os.SEEK_SET)
            os.write(file, str(os.getpid()).encode("ascii"))
            yield
        finally:
            _unlock(file)
    finally:
        os.close(file)


def running_worker(settings: Settings) -> int | None:
    """The process ID of the worker that runs on this data folder."""
    try:
        file = os.open(_lock_path(settings), os.O_RDWR)
    except FileNotFoundError:
        return None
    try:
        # Someone else who only looks holds the lock for a moment; a worker keeps it.
        for _ in range(_PROBES):
            if _try_lock(file):
                _unlock(file)
                return None
            time.sleep(_PROBE_SECONDS)
        os.lseek(file, 0, os.SEEK_SET)
        written = os.read(file, 20)
        return int(written) if written.isdigit() else None
    finally:
        os.close(file)


# Running


@contextmanager
def _stop_on_signals(stop: threading.Event) -> Iterator[None]:
    """Let Ctrl+C and a supervisor set `stop`; only the main thread can listen to signals."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    def ask(_number: int, _frame: FrameType | None) -> None:
        stop.set()

    numbers = [signal.SIGINT, signal.SIGTERM]
    if sys.platform == "win32":
        numbers.append(signal.SIGBREAK)
    before = {number: signal.signal(number, ask) for number in numbers}
    try:
        yield
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)


def run_worker(
    settings: Settings,
    *,
    detector: Detector | None = None,
    cases: Sequence[RefundCase] | None = None,
    recordings: Path | None = None,
    record: bool = False,
    replay_delay_seconds: float = 0,
    transport: httpx2.BaseTransport | None = None,
    queue_seconds: float = 30,
    send_seconds: float = 5,
    retry_seconds: float = 1,
    stop: threading.Event | None = None,
) -> None:
    """Work until `stop` is set or the process is asked to end, then return within 5 seconds.

    A model call that does not answer keeps its thread, so a program must then end itself with
    `os._exit`. Raises `WorkerRunning` if the data folder has a worker. Without a `detector` of
    personal data it loads the real one, which takes seconds, and raises `DetectorFailed` before
    it has touched the data folder if there is none.
    """
    if record and (recordings is None or settings.model_mode != "live"):
        raise ValueError("to record, a worker needs a folder of recordings and live models")
    stop = stop or threading.Event()
    if detector is None:
        # Before the lock, which tells the supervisor that the worker has started.
        with _stop_on_signals(stop):
            detector = load_detector()
        if stop.is_set():
            return
    with _only_worker(settings), _stop_on_signals(stop):
        engine = store.make_engine(settings.app_db_path)
        store.init_db(engine)
        telemetry = start_telemetry(settings)
        # DBOS and the libraries put their spans on the global provider.
        trace.set_tracer_provider(telemetry.provider)
        work = WorkQueue(settings, engine)
        # Before anything is sent and before DBOS goes on with what it has.
        stop_old_work(engine, telemetry.engine, work)
        sender = make_sender(settings, telemetry.engine)
        if sender is not None:
            sender.recover()
        models = RecordedModels(
            engine,
            telemetry,
            settings,
            recordings=recordings,
            record=record,
            replay_delay_seconds=replay_delay_seconds,
            transport=transport,
        )
        workflows = Workflows(
            engine,
            SQLAlchemyDatasource.create(str(engine.url), engine=engine),
            models,
            telemetry,
            cases=load_served() if cases is None else cases,
            detector=detector,
            retry_seconds=retry_seconds,
            settings=settings,
        )
        try:
            with _sending(sender, send_seconds, stop):
                _launch(settings, workflows)
                _look_for_work(work, queue_seconds, stop)
        finally:
            workflows.stop(_FINISH_SECONDS)
            _within(_SHUTDOWN_SECONDS, lambda: DBOS.destroy(destroy_registry=True))
            work.close()
            models.close()
            telemetry.close()
            engine.dispose()


def _launch(settings: Settings, workflows: Workflows) -> None:
    """Start DBOS, which also goes on with what an earlier worker left."""
    with closing(sqlite3.connect(settings.dbos_db_path)) as connection:
        connection.execute("PRAGMA journal_mode=WAL")
    config: DBOSConfig = {
        "name": APPLICATION,
        "system_database_url": dbos_url(settings),
        "application_version": APPLICATION_VERSION,
        "executor_id": _EXECUTOR,
        "enable_otlp": True,
        "log_level": "WARNING",
    }
    DBOS(config=config)
    workflows.register()
    DBOS.launch()
    for queue, at_once in (
        (CASE_QUEUE, _CASES_AT_ONCE),
        (DECISION_QUEUE, _DECISIONS_AT_ONCE),
        (QUESTION_QUEUE, _QUESTIONS_AT_ONCE),
    ):
        DBOS.register_queue(queue, worker_concurrency=at_once, polling_interval_sec=_POLL_SECONDS)


def _look_for_work(work: WorkQueue, queue_seconds: float, stop: threading.Event) -> None:
    """Queue saved work that DBOS does not have, now and every `queue_seconds`, until `stop`."""
    due = time.monotonic()
    while not stop.is_set():
        if time.monotonic() >= due:
            work.submit_forgotten()
            due = time.monotonic() + queue_seconds
        # In short waits, because on Windows a signal does not end a wait.
        stop.wait(min(_POLL_SECONDS, max(0, due - time.monotonic())))


@contextmanager
def _sending(sender: Sender | None, seconds: float, stop: threading.Event) -> Iterator[None]:
    """Send telemetry in a thread of its own, so that it never holds up a case."""
    if sender is None:
        yield
        return
    ended = threading.Event()

    def send() -> None:
        while not (stop.is_set() or ended.wait(seconds)):
            sender.send_due()

    thread = threading.Thread(target=send, name="telemetry-sender", daemon=True)
    thread.start()
    try:
        yield
    finally:
        ended.set()
        thread.join(_SENDER_SECONDS)
        if not thread.is_alive():
            sender.close()


def _within(seconds: float, action: Callable[[], None]) -> None:
    """Run an action, and stop waiting for it after that time."""
    thread = threading.Thread(target=action, daemon=True)
    thread.start()
    thread.join(seconds)
