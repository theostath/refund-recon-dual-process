"""The A2A demo: the official client follows a case while its worker is killed and replaced.

The console runs in this process, on a free port, and the worker in one of its own.
`tests/t14_a2a/INTERFACE.md` gives the exact behaviour. Folder, accounts, Ctrl+C, words and
expectations are those of `recon demo`.
"""

import asyncio
import logging
import socket
import textwrap
import threading
import time
from collections.abc import Callable, Sequence
from contextlib import suppress
from functools import partial
from pathlib import Path
from typing import Any

import httpx2
import uvicorn
from a2a.client import Client, ClientConfig, ClientFactory
from a2a.types import SendMessageRequest, StreamResponse
from a2a.utils.constants import AGENT_CARD_WELL_KNOWN_PATH
from a2a.utils.errors import A2AError
from google.protobuf.json_format import MessageToDict, ParseDict  # type: ignore[import-untyped]

from recon import store
from recon.clients import create_client, issue_token
from recon.config import Settings
from recon.console.app import create_app
from recon.console.routes import Console
from recon.demo import RECORDINGS, DemoError, _create_accounts, _Interrupts, _new_folder
from recon.demo_report import (
    _CHECKS,
    Records,
    Told,
    _check_attempts,
    _check_costs,
    _check_decision,
    _check_ledger,
    _check_states,
    _check_trace,
    cause_text,
    say,
    tell,
    tell_end,
)
from recon.domain import Decision, case_workflow_id, decision_workflow_id, outside_run_id
from recon.facts import RefundCase
from recon.interfaces import a2a
from recon.supervisor import NoWorker, Supervisor, WorkerFailed

_HOST = "127.0.0.1"
_CRASH_POINT = "mid_model_call"
_MESSAGE_ID = "demo-message-1"
_WIDTH = 100
_INTRODUCTION = (
    "Another agent hands over a refund case with A2A, a protocol between agents, and follows it. "
    "Halfway, the worker (the program that does the work) is killed. Another one goes on, and the "
    "agent notices nothing but a pause."
)

# Reached only if something is wrong.
_SERVER_SECONDS = 20
_STORY_SECONDS = 140
_SILENCE_SECONDS = 60  # an open stream says something every 15 seconds
_POLL_SECONDS = 0.1


def tell_story(
    settings: Settings,
    *,
    check: bool,
    recordings: Path | None,
    command: Sequence[str] | None,
    cases: Sequence[RefundCase] | None,
    case_id: str,
) -> None:
    """Run the whole demo in a new folder; see `recon.cli.demo_a2a.run_demo`."""
    # The report says what matters; without a handler, warnings would go to the terminal.
    logging.getLogger().addHandler(logging.NullHandler())
    with _Interrupts() as interrupts:
        folder = _new_folder(settings.data_dir)
        settings = settings.model_copy(update={"data_dir": folder})
        supervisor = Supervisor(settings, recordings=recordings or RECORDINGS, command=command)
        demo = _Demo(settings, supervisor, cases, case_id)
        try:
            try:
                demo.run(check=check)
            except WorkerFailed as error:
                raise DemoError(str(error)) from error
            except TimeoutError as error:
                raise DemoError(f"it took longer than {_STORY_SECONDS} seconds") from error
            except (A2AError, httpx2.HTTPError) as error:
                raise DemoError(f"the client got no answer ({type(error).__name__})") from error
            finally:
                with interrupts.held():
                    demo.close()
        finally:
            with interrupts.held():
                demo.close()  # again, because the only Ctrl+C can come just before the first one


class _Demo:
    """One console, one client and one case, with at most one worker at a time."""

    def __init__(
        self,
        settings: Settings,
        supervisor: Supervisor,
        cases: Sequence[RefundCase] | None,
        case_id: str,
    ) -> None:
        """Make the databases, the accounts and the client's token; nothing runs yet."""
        self._supervisor = supervisor
        self._case_id = case_id
        self._listener = socket.create_server((_HOST, 0))
        port = self._listener.getsockname()[1]
        self._origin = f"http://{_HOST}:{port}"
        app = create_app(settings, supervisor=supervisor, cases=cases, interfaces=[a2a], port=port)
        console: Console = app.state.console
        self._service = console.service
        accounts = _create_accounts(settings)
        self._operator = accounts["operator"][0]
        self._approver, self._approver_name = accounts["senior_approver"]  # may decide any case
        with store.write_session(console.engine) as session:
            client = create_client(
                session,
                name="demo-agent",
                owner_id=self._operator.removeprefix("user:"),
                actor="cli:local",
            )
            self._token = issue_token(
                session,
                client_id=client.id,
                interface="a2a",
                scopes=["investigations:create", "investigations:read"],
                actor="cli:local",
            ).token
        self._task_id = outside_run_id("a2a", client.id, _MESSAGE_ID)
        self._told = Told(self._task_id, case_id, _CRASH_POINT)
        self._records = Records(settings)
        self._server = uvicorn.Server(
            uvicorn.Config(
                app, lifespan="on", log_config=None, access_log=False, timeout_graceful_shutdown=2
            )
        )
        self._thread = threading.Thread(
            target=self._server.run, kwargs={"sockets": [self._listener]}, daemon=True
        )

    def run(self, *, check: bool) -> None:
        """Tell the story, and look at the databases if asked to."""
        print(textwrap.fill(_INTRODUCTION, _WIDTH))
        say()
        tell("Mode", "replay. Saved model answers are used: no key, no network, nothing to pay.")
        self._thread.start()
        deadline = time.monotonic() + _SERVER_SECONDS
        while not self._server.started:
            if not self._thread.is_alive() or time.monotonic() > deadline:
                raise DemoError("the console did not start")
            time.sleep(_POLL_SECONDS)
        self._service.arm_crash_point(
            actor=self._operator, name=_CRASH_POINT, case_id=self._case_id, system="system2"
        )
        asyncio.run(self._story())
        say()
        tell_end(self._records, self._told, live=False)
        if check:
            self._check()

    def close(self) -> None:
        """End the worker and the console; may be called again."""
        with suppress(NoWorker):
            self._supervisor.kill()
        self._server.should_exit = True
        if self._thread.is_alive():
            self._thread.join()
        self._listener.close()
        self._records.close()

    # The story

    async def _story(self) -> None:
        """Follow the case and mind the worker at once, until the case has ended."""
        async with asyncio.timeout(_STORY_SECONDS):
            process_id = await self._start_worker()
            tell("Worker started", f"process {process_id}")
            replaced = asyncio.Event()
            following = asyncio.create_task(self._follow(replaced))
            minding = asyncio.create_task(self._mind_worker(process_id, replaced))
            try:
                await asyncio.wait((following, minding), return_when=asyncio.FIRST_COMPLETED)
                # Minding ends only with an error.
                await (following if following.done() else minding)
            finally:
                following.cancel()
                minding.cancel()
                await asyncio.gather(following, minding, return_exceptions=True)
            await self._finish()

    async def _start_worker(self) -> int:
        """Start a worker, and give its process ID."""
        return (await asyncio.to_thread(self._supervisor.start)).process_id

    async def _mind_worker(self, process_id: int, replaced: asyncio.Event) -> None:
        """Start a new worker after the kill; raise if one ends in any other way."""
        await self._until(lambda: self._supervisor.running() != process_id)
        if not self._was_killed():
            raise DemoError("the worker ended by itself, before its work was done")
        workflow_id = case_workflow_id(self._task_id, self._case_id)
        workflow = (await asyncio.to_thread(self._records.workflows)).get(workflow_id)
        if workflow is None or workflow.status != "PENDING":
            raise DemoError("the killed worker left no unfinished work")
        tell("Worker killed", f"process {process_id}, while System 2 was being asked.")
        following = await self._start_worker()
        tell("Worker restarted", f"process {following} goes on where the other one stopped.")
        replaced.set()
        await self._until(lambda: self._supervisor.running() != following)
        raise DemoError("the second worker ended by itself, before its work was done")

    async def _follow(self, replaced: asyncio.Event) -> None:
        """Send the case with the official client, and tell each event of the stream."""
        headers = {"Authorization": f"Bearer {self._token}"}
        async with httpx2.AsyncClient(
            headers=headers, timeout=_SILENCE_SECONDS, trust_env=False
        ) as http:
            factory = ClientFactory(ClientConfig(httpx_client=http))
            client = await factory.create_from_url(self._origin)
            tell("Agent Card", f"found at {self._origin}{AGENT_CARD_WELL_KNOWN_PATH}")
            tell("Message sent", f"please look at {self._case_id}")
            await self._follow_task(client, replaced)

    async def _follow_task(self, client: Client, replaced: asyncio.Event) -> None:
        """Read the stream to its end, and approve when a person is needed."""
        message = {
            "messageId": _MESSAGE_ID,
            "role": "ROLE_USER",
            "parts": [{"data": {"case_id": self._case_id}}],
        }
        request = ParseDict({"message": message}, SendMessageRequest())
        state, approved = "", False
        async for event in client.send_message(request):
            status = _status_of(event)
            if status is None:
                continue
            state = status["state"].removeprefix("TASK_STATE_")
            text, data = status["message"]["parts"]
            tell("Task", f"{state}. {text['text']}")
            if state != "AUTH_REQUIRED":
                continue
            if approved:
                raise DemoError("the decision was given back, so nothing was posted")
            await self._expect_kill(replaced)
            await self._approve(data["data"])
            approved = True
        await self._expect_kill(replaced)
        if state != "COMPLETED" or not approved:
            raise DemoError(f"the task ended as {state or 'nothing'}, without an approval")

    async def _expect_kill(self, replaced: asyncio.Event) -> None:
        """Wait until the killed worker is replaced, or raise if none was killed."""
        if not self._was_killed():
            raise DemoError(f"no worker was killed: the crash point {_CRASH_POINT} did not fire")
        await replaced.wait()

    async def _approve(self, investigation: dict[str, Any]) -> None:
        """Approve in the place of a person; the client itself could not."""
        (item,) = self._records.rows(store.review_items, run_id=self._task_id)
        candidate = investigation["candidate"]
        if candidate is None:
            raise DemoError(f"{self._case_id} has no proposal: {self._why(item['cause'])}")
        amount = f"EUR {candidate['amount_cents'] / 100:.2f}"
        tell("Proposal", f"{candidate['type']}, {amount}")
        await asyncio.to_thread(
            self._service.decide,
            actor=self._approver,
            review_item_id=item["id"],
            decision=Decision(kind="approve"),
        )
        tell("Approved by", f"the script, with the account {self._approver_name}.")

    def _why(self, cause: str) -> str:
        """Why there is nothing to approve."""
        error = str(self._records.case(self._task_id, self._case_id)["error"] or "")
        if error.startswith("no recording for request"):
            return "there is no saved model answer for it"
        return cause_text(cause)

    async def _finish(self) -> None:
        """Wait until the worker has nothing left to do for the case."""
        items = self._records.rows(store.review_items, run_id=self._task_id)
        needed = [case_workflow_id(self._task_id, self._case_id)]
        needed += [decision_workflow_id(item["id"]) for item in items]
        for workflow_id in needed:
            await self._until(partial(self._records.finished, workflow_id))

    async def _until(self, condition: Callable[[], bool]) -> None:
        """Wait for something that has to be looked up."""
        while not await asyncio.to_thread(condition):
            await asyncio.sleep(_POLL_SECONDS)

    def _was_killed(self) -> bool:
        """Whether the crash point has fired."""
        points = self._records.rows(store.crash_points, case_id=self._case_id)
        return any(point["cleared_at"] is not None for point in points)

    # The expectations

    def _check(self) -> None:
        """Print which expectations hold, or raise at the first that does not."""
        records, told = self._records, [self._told]
        checks = {
            "attempts": _check_attempts(records, told),
            "states": _check_states(records, told, records.workflows(), clear=""),
            "decision": _check_decision(records, told),
            "ledger": _check_ledger(records, told),
            "trace": _check_trace(records, told),
            "costs": _check_costs(records, told),
        }
        say()
        for name, problems in checks.items():
            for _, what in problems:
                raise DemoError(f"the check {name} failed: {what}")
            tell("OK", f"{name}: {_CHECKS[name]}")
        if len(records.entries(self._told)) != 1:
            raise DemoError("the check failed: the ledger has no entry for the case")
        tell("Result", "passed")


def _status_of(event: StreamResponse) -> dict[str, Any] | None:
    """The status that an event tells, if it tells one."""
    found: dict[str, Any] = MessageToDict(event)
    told = found.get("task") or found.get("statusUpdate")
    return None if told is None else told["status"]
