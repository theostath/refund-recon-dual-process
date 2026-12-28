"""The demo: a worker is killed in the middle of a case, and another one finishes it.

The demo starts `recon worker` as a process of its own and does everything else through
`recon.service.Service`. `tests/t11_demo/INTERFACE.md` gives the exact behaviour, and
`recon.demo_report` the words and the expectations.
"""

import json
import logging
import os
import secrets
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass, replace
from pathlib import Path
from types import FrameType
from typing import Any, Self

from pydantic import SecretStr

from recon import store
from recon.config import Settings
from recon.demo_report import (
    Kill,
    Records,
    Told,
    cause_text,
    problem_text,
    say,
    tell,
    tell_calls,
    tell_case,
    tell_check,
    tell_end,
    tell_first_look,
    tell_kill,
    tell_proposal,
    tell_start,
)
from recon.domain import (
    FINAL_STATES,
    Decision,
    Role,
    case_workflow_id,
    decision_workflow_id,
)
from recon.generate import DATA_DIR, load_served
from recon.identity import create_user
from recon.permissions import PermissionDenied
from recon.service import Service
from recon.telemetry import read_status, start_telemetry
from recon.worker import running_worker
from recon.workflows import LEDGER_CRASH_POINT

RECORDINGS = DATA_DIR.parent / "tests" / "recordings"

# The settings that only a live demo takes from the person.
LIVE_SETTINGS = (
    "typesafe_api_key",
    "openrouter_api_key",
    "budget_usd",
    "langfuse_public_key",
    "langfuse_secret_key",
    "langfuse_base_url",
)

_STORY = "case-f3f649a4"
_CLEAR = "case-07e5ff12"
_PLANTED = "case-39522034"
_ACCOUNTS: tuple[Role, ...] = ("operator", "approver", "senior_approver")

# Reached only if something is wrong; each wait also ends when the worker does.
_START_SECONDS = 60
_REPLAY_SECONDS = 120
_LIVE_SECONDS = 900
_SEND_SECONDS = 15
_POLL_SECONDS = 0.05

# A worker stops within 5 seconds. What does not is ended in rougher ways.
_ASK_SECONDS = 10
_FORCE_SECONDS = 5

# The pipe on its standard input closes when the demo ends, in whatever way, and then the worker
# ends itself. The modules come first, because loading one can block while the pipe is being read;
# spaCy, which the worker loads only when it runs, would then hang for ever on Windows.
_WORKER_PROGRAM = """
import os, sys, threading
import spacy
import recon.worker
from recon.cli import main
def end_with_the_demo():
    sys.stdin.buffer.read()
    os._exit(1)
threading.Thread(target=end_with_the_demo, daemon=True).start()
sys.exit(main())
"""


class DemoError(Exception):
    """The demo cannot go on; the message is for the person."""


class _WorkerEnded(DemoError):
    """The worker ended while something was expected of it."""

    def __init__(self, exit_code: int) -> None:
        """Keep the exit code."""
        super().__init__(
            f"the worker ended by itself, with exit code {exit_code}, before its work was done"
        )
        self.exit_code = exit_code


@dataclass(frozen=True)
class Options:
    """What was asked for on the command line."""

    crash_points: tuple[str, ...]
    every_case: bool
    check: bool
    record: bool
    model: str
    effort: str
    recordings: Path


def run_demo(options: Options, settings: Settings) -> None:
    """Tell the story in a new folder below the data folder.

    Raises `DemoError` if it cannot be finished or an expectation fails. No worker is left when
    this returns or raises.
    """
    # The report says what matters; without a handler, warnings would go to the terminal.
    logging.getLogger().addHandler(logging.NullHandler())
    with _Interrupts() as interrupts:
        folder = _new_folder(settings.data_dir)
        demo = _Demo(options, settings.model_copy(update={"data_dir": folder}), interrupts)
        try:
            try:
                demo.run()
            finally:
                demo.close()
        finally:
            demo.close()  # again, because the only Ctrl+C can come just before the first one


def _new_folder(data_dir: Path) -> Path:
    """A folder that nobody has used, with its whole path, as the worker runs inside it."""
    name = f"{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}"
    folder = data_dir.resolve() / "demo" / name
    folder.mkdir(parents=True)
    return folder


# Ctrl+C


class _Interrupts:
    """Turns the first Ctrl+C into a `KeyboardInterrupt`, and ignores the others.

    All that follows the first one is the end of the demo, which must not be cut off.
    """

    def __init__(self) -> None:
        """Nothing has happened yet."""
        self._raised = False
        self._holding = False
        self._waiting = False

    def __enter__(self) -> Self:
        """Listen, if this is the main thread; no other one gets signals."""
        self._listens = threading.current_thread() is threading.main_thread()
        if self._listens:
            self._before = signal.signal(signal.SIGINT, self._arrived)
        return self

    def __exit__(self, *_error: object) -> None:
        """Give the signal back."""
        if self._listens:
            signal.signal(signal.SIGINT, self._before)

    def _arrived(self, _number: int, _frame: FrameType | None) -> None:
        if self._holding:
            self._waiting = True
        else:
            self._raise_once()

    def _raise_once(self) -> None:
        if not self._raised:
            self._raised = True
            raise KeyboardInterrupt

    @contextmanager
    def held(self) -> Iterator[None]:
        """Let the block finish before a Ctrl+C is felt."""
        outer, self._holding = self._holding, True
        try:
            yield
        finally:
            self._holding = outer
            if self._waiting and not outer:
                self._raise_once()


# The worker


def _worker_environment(settings: Settings) -> dict[str, str]:
    """Our environment, but with the demo's settings alone; keys only for live models."""
    names = [field.upper() for field in Settings.model_fields] + ["RECON_DATA_DIR"]
    ours = {
        name: value
        for name, value in os.environ.items()
        if not any(name.upper() == one or name.upper().startswith(f"{one}__") for one in names)
    }
    ours |= {"RECON_DATA_DIR": str(settings.data_dir), "MODEL_MODE": settings.model_mode}
    if settings.model_mode == "live":
        for field in LIVE_SETTINGS:
            value = getattr(settings, field)
            if isinstance(value, SecretStr):
                value = value.get_secret_value()
            if value is not None:
                ours[field.upper()] = str(value)
    return ours


class _Worker:
    """A `recon worker` that this process started."""

    def __init__(self, settings: Settings, arguments: Sequence[str]) -> None:
        """Start it in the demo's folder, which has no `.env`."""
        self._settings = settings
        flags = 0
        if sys.platform == "win32":  # there, only a group of its own can be asked to stop
            flags = subprocess.CREATE_NEW_PROCESS_GROUP
        with (settings.data_dir / "worker.log").open("ab") as log:
            self._process = subprocess.Popen(  # noqa: S603 - our own program
                [sys.executable, "-P", "-c", _WORKER_PROGRAM, "worker", *arguments],
                cwd=settings.data_dir,
                env=_worker_environment(settings),
                stdin=subprocess.PIPE,
                stdout=log,
                stderr=log,
                creationflags=flags,
            )
        self.process_id = 0  # known once it has the data folder

    def exit_code(self) -> int | None:
        """The exit code, or `None` while it lives."""
        return self._process.poll()

    def stop(self) -> None:
        """End it, and come back when it has ended, not only its launcher."""
        for ask, seconds in (
            (self._ask, _ASK_SECONDS),
            (self._close_pipe, _FORCE_SECONDS),
            (self._process.kill, _FORCE_SECONDS),
        ):
            if self._process.poll() is None:
                ask()
                with suppress(subprocess.TimeoutExpired):
                    self._process.wait(seconds)
        self._close_pipe()
        deadline = time.monotonic() + _FORCE_SECONDS
        while (left := running_worker(self._settings)) is not None:
            if time.monotonic() > deadline:
                raise DemoError(f"the worker did not end; please end process {left}")
            time.sleep(_POLL_SECONDS)

    def _ask(self) -> None:
        """Ask it to stop, which it does within 5 seconds."""
        with suppress(OSError):  # without a console there is no Ctrl+Break
            if sys.platform == "win32":
                self._process.send_signal(signal.CTRL_BREAK_EVENT)
            else:
                self._process.terminate()

    def _close_pipe(self) -> None:
        """Make it end itself at once."""
        if self._process.stdin is not None:
            with suppress(OSError):
                self._process.stdin.close()


# The story


def _create_accounts(service_settings: Settings) -> dict[Role, tuple[str, str]]:
    """The actor and the name of an account for each role; nobody learns the passwords."""
    engine = store.make_engine(service_settings.app_db_path)
    try:
        with store.write_session(engine) as session:
            users = [
                create_user(
                    session,
                    username=f"demo-{role.replace('_', '-')}",
                    password=secrets.token_urlsafe(18),
                    role=role,
                    actor="cli:local",
                )
                for role in _ACCOUNTS
            ]
    finally:
        engine.dispose()
    return {user.role: (f"user:{user.id}", user.username) for user in users}


def _other_cases() -> tuple[str, ...]:
    """The cases of the demo set that come after the story."""
    named = json.loads((DATA_DIR / "index.json").read_text(encoding="utf-8"))["first_cases"]
    return (
        _CLEAR,
        named["forty-short-airline-cancelled"],
        named["forty-short-customer-changed-mind"],
        _PLANTED,
    )


def saved_cases() -> frozenset[str]:
    """The cases that need a model and have saved answers in `RECORDINGS`."""
    return frozenset({_STORY, *_other_cases()} - {_CLEAR})


class _Demo:
    """One demo in one folder, with at most one worker at a time."""

    def __init__(self, options: Options, settings: Settings, interrupts: _Interrupts) -> None:
        """Make the databases and the accounts; no worker is started yet."""
        self._options = options
        self._settings = settings
        self._interrupts = interrupts
        self._live = settings.model_mode == "live"
        self._service = Service(settings)
        self._telemetry = start_telemetry(settings)
        self._records = Records(settings)
        self._accounts = _create_accounts(settings)
        self._operator = self._accounts["operator"][0]
        self._other_ids = _other_cases()
        self._cases = {case.id: case for case in load_served()}
        self._worker: _Worker | None = None
        self._told: list[Told] = []
        self._problems: list[str] = []

    def run(self) -> None:
        """Tell every case, and look at the expectations if asked to."""
        options = self._options
        tell_start(
            live=self._live,
            model=options.model,
            effort=options.effort,
            budget_usd=self._settings.budget_usd,
        )
        for number, point in enumerate(options.crash_points):
            if number > 0:  # a posted case cannot be started again in the same book
                self._service.open_book(actor=self._operator)
            self._told.append(self._tell_story(point))
        if options.every_case:
            run_id = self._start(self._other_ids)
            for case_id in self._other_ids:
                self._told.append(self._tell_other(Told(run_id, case_id)))
        self._let_send()
        self._stop_worker()
        say()
        tell("Saved in", f"demo/{self._settings.data_dir.name}")
        if options.check and not tell_check(self._records, self._told, clear=_CLEAR):
            self._problems.append("the check failed; the lines with FAILED say what was found")
        if self._problems:
            raise DemoError(self._problems[0])

    def close(self) -> None:
        """End the worker and let everything go; may be called again."""
        with self._interrupts.held():
            try:
                self._stop_worker()
            finally:
                self._service.close()
                self._telemetry.close()
                self._records.close()

    # The worker

    def _start_worker(self) -> _Worker:
        """Start a worker, and wait until it has the data folder."""
        options = self._options
        arguments = ["--recordings", str(options.recordings.resolve())]
        if options.record:
            arguments.append("--record")
        with self._interrupts.held():
            worker = self._worker = _Worker(self._settings, arguments)
        seen: list[int | None] = [None]

        def known() -> int | None:
            # Twice the same: at first the file can still have the ID of the worker before.
            seen.append(running_worker(self._settings))
            return seen[-1] if seen[-1] == seen[-2] else None

        worker.process_id = self._wait(known, "the worker to start", _START_SECONDS)
        return worker

    def _stop_worker(self) -> None:
        """End the worker if there is one."""
        with self._interrupts.held():
            if self._worker is not None:
                self._worker.stop()
                self._worker = None

    def _wait[T](self, look: Callable[[], T | None], what: str, seconds: float = 0) -> T:
        """Look until there is something, the worker has ended or the time is over."""
        seconds = seconds or (_LIVE_SECONDS if self._live else _REPLAY_SECONDS)
        deadline = time.monotonic() + seconds
        while True:
            # Read first, so that the last look sees all that the worker did.
            exit_code = None if self._worker is None else self._worker.exit_code()
            found = look()
            if found is not None:
                return found
            if exit_code is not None:
                raise _WorkerEnded(exit_code)
            if time.monotonic() > deadline:
                raise DemoError(f"waited {seconds:.0f} seconds in vain for {what}")
            time.sleep(_POLL_SECONDS)

    def _let_send(self) -> None:
        """Give the worker a moment to send the last steps to Langfuse, if it is set up."""
        settings = self._settings
        if not self._live or not (settings.langfuse_public_key and settings.langfuse_secret_key):
            return

        def nothing_waits() -> bool | None:
            status = read_status(self._telemetry.engine)
            waiting = [
                states[state]
                for states in (status.span_states, status.score_states)
                for state in ("pending", "sending")
            ]
            return True if sum(waiting) == 0 else None

        with suppress(DemoError):  # all is stored here, whether Langfuse has it or not
            self._wait(nothing_waits, "Langfuse", _SEND_SECONDS)

    # A case

    def _start(self, case_ids: Sequence[str]) -> str:
        """Start a run with these cases."""
        options = self._options
        started = self._service.start_run(
            actor=self._operator, case_ids=case_ids, model=options.model, effort=options.effort
        )
        return started.run_id

    def _tell_story(self, point: str) -> Told:
        """The case during which a worker is killed at this point."""
        case_id = _STORY
        self._service.arm_crash_point(
            actor=self._operator,
            name=point,
            case_id=case_id,
            system=None if point == LEDGER_CRASH_POINT else "system2",
        )
        told = Told(self._start([case_id]), case_id, point)
        tell_case(self._cases[case_id])
        earlier = self._worker
        worker = earlier or self._start_worker()
        tell_first_look(self._wait(lambda: self._looked_at(told), "Jev's first look"))
        still = ", the same one as at the end of the case before" if earlier else ""
        say()
        tell("Worker started", f"process {worker.process_id}{still}")
        if point != LEDGER_CRASH_POINT:
            told = self._expect_kill(told, case_workflow_id(told.run_id, case_id))
        told = self._tell_rest(told)
        if told.kill is None and not self._options.check:
            raise DemoError(f"no worker was killed: the crash point {point} did not fire")
        return told

    def _tell_other(self, told: Told) -> Told:
        """A case that nothing happens to."""
        tell_case(self._cases[told.case_id])
        if told.case_id != _CLEAR:
            tell_first_look(self._wait(lambda: self._at_rest(told), "the models"))
        return self._tell_rest(told)

    def _tell_rest(self, told: Told) -> Told:
        """The proposal, the decision and the end of a case."""
        row = self._wait(lambda: self._at_rest(told), "the end of the investigation")
        if told.kill is not None:
            tell_calls(self._records, told, told.kill)
        if row["state"] == "in_review":
            item = self._newest_item(told)
            if not tell_proposal(row, item, self._records.names(told)):
                self._leave(told, row, item, "has no proposal")
                return told
            self._decide(item["id"])
            workflow_id = decision_workflow_id(item["id"])
            if told.point == LEDGER_CRASH_POINT:
                told = self._expect_kill(told, workflow_id)
            row = self._wait(lambda: self._at_rest(told, workflow_id), "the decision")
            if told.kill is not None and told.point == LEDGER_CRASH_POINT:
                tell_calls(self._records, told, told.kill)
            if row["state"] == "in_review":
                self._leave(told, row, self._newest_item(told), "was given back")
                return told
        tell_end(self._records, told, live=self._live)
        return told

    def _looked_at(self, told: Told) -> dict[str, Any] | None:
        """The case, once Jev's look at it is saved or it got no further."""
        row = self._records.case(told.run_id, told.case_id)
        going_on = row["state"] in ("queued", "investigating") and row["reasons"] is None
        return None if going_on else row

    def _at_rest(self, told: Told, workflow_id: str | None = None) -> dict[str, Any] | None:
        """The case, once it needs a person or has ended, and the work on it is finished."""
        row = self._records.case(told.run_id, told.case_id)
        if row["state"] != "in_review" and row["state"] not in FINAL_STATES:
            return None
        needed = workflow_id or case_workflow_id(told.run_id, told.case_id)
        return row if self._records.finished(needed) else None

    def _newest_item(self, told: Told) -> dict[str, Any]:
        """What a person was asked last about a case."""
        where = {"run_id": told.run_id, "case_id": told.case_id}
        return self._records.rows(store.review_items, **where)[-1]

    def _leave(self, told: Told, row: dict[str, Any], item: dict[str, Any], what: str) -> None:
        """Leave a case that nobody can decide. Only the check goes on after it."""
        why = self._why(row, item)
        problem = f"{told.case_id} {what}: {why}"
        if not self._options.check:
            raise DemoError(problem)
        self._problems.append(problem)
        tell("Ended", f"not yet, it waits for a person (in_review). It {what}: {why}.")

    def _why(self, row: dict[str, Any], item: dict[str, Any]) -> str:
        """Why a case has nothing to approve."""
        error = str(row["error"] or "")
        if error.startswith("no recording for request"):
            return (
                f"there is no saved answer from {self._options.model} with effort "
                f"{self._options.effort}. With --live, the real models are asked"
            )
        cause = cause_text(item["cause"])
        return f"{cause}: {problem_text(error)}" if error else cause

    # The kill

    def _expect_kill(self, told: Told, workflow_id: str) -> Told:
        """Wait until the worker dies at the crash point, and start another one."""
        point, worker = str(told.point), self._worker
        assert worker is not None  # noqa: S101 - the caller has started it
        try:
            self._wait(lambda: self._at_rest(told, workflow_id), "the crash point")
        except _WorkerEnded as ended:
            exit_code = ended.exit_code
            armed = self._records.rows(store.crash_points, name=point, case_id=told.case_id)
            if not armed or armed[-1]["cleared_at"] is None:
                raise
        else:
            return told  # the worker still lives
        self._stop_worker()  # it has ended; this makes sure that no part of it is left
        found = self._records.workflows().get(workflow_id)
        kill = Kill(
            process_id=worker.process_id,
            exit_code=exit_code,
            workflow_id=workflow_id,
            status=None if found is None else found.status,
            restarted=0,
        )
        tell_kill(kill, point)
        kill = replace(kill, restarted=self._start_worker().process_id)
        tell("Worker restarted", f"process {kill.restarted} goes on where the other one stopped")
        return replace(told, kill=kill)

    # The decision

    def _decide(self, review_item_id: str) -> None:
        """Let the person at the terminal decide, or else approve, and say who did."""
        asked = not self._options.check and _at_a_terminal()
        approve = _ask() if asked else True
        decision = Decision(kind="approve" if approve else "reject")
        who, name = self._save_decision(review_item_id, decision)
        tell(
            "Approved by" if approve else "Rejected by",
            f"{'you' if asked else 'the script'}, with the account {name}{who}.",
        )

    def _save_decision(self, review_item_id: str, decision: Decision) -> tuple[str, str]:
        """Decide as an approver, or as a senior one if the case needs that."""
        actor, name = self._accounts["approver"]
        try:
            self._service.decide(actor=actor, review_item_id=review_item_id, decision=decision)
        except PermissionDenied as error:
            if error.code != "needs_senior":
                raise
        else:
            return "", name
        actor, name = self._accounts["senior_approver"]
        self._service.decide(actor=actor, review_item_id=review_item_id, decision=decision)
        return ", as only a senior approver may decide this case", name


def _at_a_terminal() -> bool:
    """Whether a person can see the question and answer it."""
    return all(end is not None and end.isatty() for end in (sys.stdin, sys.stdout))


def _ask() -> bool:
    """Ask until the answer is yes or no."""
    while True:
        print("Do you approve this (y/n)? ", end="", flush=True)
        try:
            line = sys.stdin.readline()
        except KeyboardInterrupt:
            print()
            raise
        if not line:
            print()
            raise DemoError("the input ended without an answer, so nothing was decided")
        answer = line.strip().lower()
        if answer in ("y", "yes"):
            return True
        if answer in ("n", "no"):
            return False
