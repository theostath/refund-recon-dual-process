"""The A2A server at `/a2a`, with its public Agent Card (contract section 7).

The tasks of the protocol are the investigations of `recon.service`; nothing is kept here but the
number of open streams. `tests/t14_a2a/INTERFACE.md` gives the exact behaviour.
"""

import asyncio
import json
import logging
import re
import time
import uuid
from collections import Counter
from collections.abc import AsyncGenerator, Callable, Iterator
from contextlib import AbstractAsyncContextManager, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial
from typing import Any, Final, override

import sqlalchemy as sa
from a2a.server.context import ServerCallContext
from a2a.server.events import Event
from a2a.server.request_handlers.request_handler import RequestHandler
from a2a.server.request_handlers.response_helpers import build_error_response
from a2a.server.routes import create_agent_card_routes
from a2a.server.routes.common import DefaultServerCallContextBuilder
from a2a.server.routes.jsonrpc_dispatcher import JsonRpcDispatcher
from a2a.types import (
    AgentCard,
    CancelTaskRequest,
    DeleteTaskPushNotificationConfigRequest,
    GetExtendedAgentCardRequest,
    GetTaskPushNotificationConfigRequest,
    GetTaskRequest,
    ListTaskPushNotificationConfigsRequest,
    ListTaskPushNotificationConfigsResponse,
    ListTasksRequest,
    ListTasksResponse,
    Role,
    SendMessageRequest,
    SubscribeToTaskRequest,
    Task,
    TaskArtifactUpdateEvent,
    TaskPushNotificationConfig,
    TaskState,
    TaskStatusUpdateEvent,
)
from a2a.utils.constants import DEFAULT_LIST_TASKS_PAGE_SIZE, MAX_LIST_TASKS_PAGE_SIZE
from a2a.utils.errors import (
    A2AError,
    InternalError,
    InvalidParamsError,
    InvalidRequestError,
    PushNotificationNotSupportedError,
    TaskNotCancelableError,
    TaskNotFoundError,
    UnsupportedOperationError,
)
from a2a.utils.telemetry import disable_tracing
from anyio import CapacityLimiter, to_thread
from fastapi import FastAPI
from google.protobuf.json_format import ParseDict  # type: ignore[import-untyped]
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route, request_response
from starlette.types import Receive, Scope, Send

from recon import store
from recon.clients import Interface, TokenRefused, authorize
from recon.console.app import Shared
from recon.console.middleware import where
from recon.domain import FINAL_STATES, CaseState
from recon.interfaces.auth import TOKEN, ClientGate
from recon.interfaces.mcp import _LIMITS as LIMIT_TEXTS
from recon.interfaces.mcp import _investigation as describe
from recon.permissions import PermissionDenied
from recon.service import ClientLimit, Investigation, RequestMismatch
from recon.service import _investigation as read_investigation

# Read when a request begins, since the tests replace the first two.
SEND_SECONDS: float = 120  # how long a blocking send waits
STREAM_SECONDS: float = 1_800  # how long a stream lasts
MAX_STREAMS = 2  # open streams of one client

Json = dict[str, Any]

_PATH = "/a2a"
_INTERFACE: Interface = "a2a"
_CREATE = "investigations:create"
_READ = "investigations:read"
_MAX_CHARACTERS = 200
_THREADS = 10
_POLL_SECONDS = 0.5
_REQUEST: Final = "recon.request"  # the key in the state of a call
_PLACES: Final = "recon.a2a_places"  # the key in the scope

_REJECTED = "TASK_STATE_REJECTED"
_COMPLETED = "TASK_STATE_COMPLETED"
_TASK_STATES: dict[CaseState, str] = {
    "queued": "TASK_STATE_SUBMITTED",
    "investigating": "TASK_STATE_WORKING",
    "in_review": "TASK_STATE_AUTH_REQUIRED",
    "decision_queued": "TASK_STATE_WORKING",
    "posted": _COMPLETED,
    "already_posted": _COMPLETED,
    "closed_match": _COMPLETED,
    "closed_no_correction": _COMPLETED,
    "closed_rejected": _COMPLETED,
    "cancelled": "TASK_STATE_CANCELED",
}

_log = logging.getLogger(__name__)


# Tasks


def _made_id(*parts: str) -> str:
    """An ID that is always the same for the same parts."""
    return uuid.uuid5(uuid.NAMESPACE_OID, ":".join(parts)).hex


def _context_id(handle: str) -> str:
    """The context of a task, which has it for itself."""
    return _made_id("context", handle)


def _state_name(state: CaseState | None) -> str:
    """The state of a task; only a refused case has no state of its own."""
    return _REJECTED if state is None else _TASK_STATES[state]


@dataclass(frozen=True)
class _Found:
    """An investigation, and when it came into its state."""

    investigation: Investigation
    changed_ms: int

    @property
    def handle(self) -> str:
        """The ID of the task."""
        return self.investigation.handle

    @property
    def state(self) -> CaseState | None:
        """The state of the case, or `None` if it was refused."""
        return self.investigation.state

    @property
    def is_final(self) -> bool:
        """Whether nothing can happen any more."""
        return self.state is None or self.state in FINAL_STATES

    @property
    def is_completed(self) -> bool:
        """Whether there is a result."""
        return _state_name(self.state) == _COMPLETED


def _status(found: _Found, *, state_only: bool = False) -> Json:
    """The status of a task: a sentence, and the investigation as data."""
    data = describe(found.investigation)
    parts: list[Json] = [{"text": data["summary"]}]
    if not state_only:
        parts.append({"data": data})
    changed = datetime.fromtimestamp(found.changed_ms / 1_000, UTC)
    return {
        "state": _state_name(found.state),
        "timestamp": changed.isoformat(timespec="milliseconds"),
        "message": {
            "messageId": _made_id("message", found.handle, str(found.state), str(found.changed_ms)),
            "role": "ROLE_AGENT",
            "taskId": found.handle,
            "contextId": _context_id(found.handle),
            "parts": parts,
        },
    }


def _artifact(found: _Found) -> Json:
    """The result of a completed task."""
    return {
        "artifactId": _made_id("artifact", found.handle),
        "parts": [{"data": describe(found.investigation)}],
    }


def _task(found: _Found, *, state_only: bool = False) -> Task:
    """The whole task, or one without anything that a token may not read."""
    task: Json = {
        "id": found.handle,
        "contextId": _context_id(found.handle),
        "status": _status(found, state_only=state_only),
    }
    if found.is_completed and not state_only:
        task["artifacts"] = [_artifact(found)]
    made: Task = ParseDict(task, Task())
    return made


def _status_event(found: _Found) -> TaskStatusUpdateEvent:
    """The event that tells a new state."""
    event = {
        "taskId": found.handle,
        "contextId": _context_id(found.handle),
        "status": _status(found),
    }
    made: TaskStatusUpdateEvent = ParseDict(event, TaskStatusUpdateEvent())
    return made


def _artifact_event(found: _Found) -> TaskArtifactUpdateEvent:
    """The event that gives the result."""
    event = {
        "taskId": found.handle,
        "contextId": _context_id(found.handle),
        "artifact": _artifact(found),
    }
    made: TaskArtifactUpdateEvent = ParseDict(event, TaskArtifactUpdateEvent())
    return made


# Errors


class _TooManyStreams(Exception):
    """A client has as many open streams as it may have."""


def _invalid(message: str) -> InvalidParamsError:
    """A request in a wrong format; the message never repeats what was sent."""
    return InvalidParamsError(message, {"code": "invalid"})


def _refused(code: str, message: str, **more: str) -> InvalidRequestError:
    """A request that the client may not make now."""
    return InvalidRequestError(message, {"code": code, **more})


def _explain(operation: str, error: Exception) -> A2AError:
    """What a client may know about an error; the text of an unexpected one could be anything."""
    match error:
        case A2AError():
            return error
        case TokenRefused():
            return _refused("token", str(error))
        case PermissionDenied():
            return _refused(error.code, str(error))
        case ClientLimit():
            return _refused("limit", LIMIT_TEXTS[error.limit], limit=error.limit)
        case _TooManyStreams():
            message = f"This client has {MAX_STREAMS} open streams already."
            return _refused("limit", message, limit="streams")
        case RequestMismatch():
            message = "This messageId was already used for another case."
            return InvalidParamsError(message, {"code": "request_mismatch"})
        case store.NotFound():
            return TaskNotFoundError("There is no task with this ID.")
        case store.StateConflict():
            return TaskNotCancelableError("The task was decided or has ended.")
    _log.error("the operation %s failed (%s)", operation, where(error))
    return InternalError("Something unexpected went wrong.", {"code": "internal"})


@contextmanager
def _explained(operation: str) -> Iterator[None]:
    """Turn every error into one of the protocol; the SDK would send and log its text."""
    try:
        yield
    except Exception as error:
        raise _explain(operation, error) from None


# What was sent


def _refuse_push(params: SendMessageRequest) -> None:
    """Refuse a message that wants the server to call an address."""
    if params.configuration.HasField("task_push_notification_config"):
        raise PushNotificationNotSupportedError


def _case_to_start(params: SendMessageRequest) -> str:
    """The case that a new message is about."""
    _refuse_push(params)
    message = params.message
    if message.context_id:
        raise _invalid("The server chooses the contextId; a new message must not have one.")
    if message.role != Role.ROLE_USER:
        raise _invalid("The role of a message must be ROLE_USER.")
    if not 1 <= len(message.message_id) <= _MAX_CHARACTERS:
        raise _invalid(f"The messageId must have 1 to {_MAX_CHARACTERS} characters.")
    # Read field by field, since turning all of it into Python can fail, for example at infinity.
    if len(message.parts) == 1 and message.parts[0].WhichOneof("content") == "data":
        fields = message.parts[0].data.struct_value.fields  # empty if it is no object
        if set(fields) == {"case_id"} and fields["case_id"].WhichOneof("kind") == "string_value":
            case_id: str = fields["case_id"].string_value
            if 1 <= len(case_id) <= _MAX_CHARACTERS:
                return case_id
    raise _invalid('A new message must have exactly one part, with the data {"case_id": "..."}.')


def _page_size(params: ListTasksRequest) -> int:
    """How many tasks a page may have."""
    if not params.HasField("page_size"):
        return DEFAULT_LIST_TASKS_PAGE_SIZE
    if not 1 <= params.page_size <= MAX_LIST_TASKS_PAGE_SIZE:
        raise _invalid(f"The pageSize must be 1 to {MAX_LIST_TASKS_PAGE_SIZE}.")
    return params.page_size


def _page_start(params: ListTasksRequest) -> tuple[int, str] | None:
    """Time and ID of the last task of the page before, which are what a page token holds."""
    if not params.page_token:
        return None
    found = re.fullmatch(r"([0-9]{1,15})-([0-9a-f]{64})", params.page_token)
    if found is None:
        raise _invalid("The pageToken is not one that this server gave.")
    return int(found[1]), found[2]


# The databases: each function checks the token in the transaction that does the work


def _own_tasks(client_id: str) -> sa.Select[Any]:
    """ID, state and time of the last change of what a client started here."""
    requests, cases = store.client_requests.c, store.cases.c
    return (
        sa.select(
            requests.run_id,
            cases.state,
            sa.func.coalesce(cases.updated_at, requests.created_at).label("changed_ms"),
        )
        .select_from(store.client_requests)
        .outerjoin(  # a refused case has a request alone
            store.cases,
            sa.and_(cases.run_id == requests.run_id, cases.case_id == requests.case_id),
        )
        .where(requests.client_id == client_id)
    )


def _is_wanted(row: sa.Row[Any], params: ListTasksRequest) -> bool:
    """Whether a task passes the filters of a list."""
    if params.status and TaskState.Value(_state_name(row.state)) != params.status:
        return False
    if params.context_id and _context_id(row.run_id) != params.context_id:
        return False
    if not params.HasField("status_timestamp_after"):
        return True
    return bool(row.changed_ms * 1_000_000 >= params.status_timestamp_after.ToNanoseconds())


class _Tasks:
    """Reads and changes the tasks of clients; may block, so it runs in threads."""

    def __init__(self, shared: Shared) -> None:
        """Use the console's service and database."""
        self._service = shared.service
        self._engine = shared.engine

    def check(self, token: str, *scopes: str) -> str:
        """Check the token for all these scopes, and give its client."""
        with store.read_session(self._engine) as session:
            for scope in scopes:
                grant = authorize(session, token=token, interface=_INTERFACE, scope=scope)
        return grant.client_id

    def start(self, token: str, message_id: str, case_id: str) -> _Found:
        """Start a case, or give the task that the same message gave before."""
        ask = partial(
            self._service.start_investigation,
            token=token,
            interface=_INTERFACE,
            case_id=case_id,
            request_key=message_id,
        )
        return self._dated(token, _CREATE, ask)

    def read(self, token: str, handle: str) -> _Found:
        """A task as it is now."""
        ask = partial(
            self._service.get_investigation, token=token, interface=_INTERFACE, handle=handle
        )
        return self._dated(token, _READ, ask)

    def written_to(self, token: str, params: SendMessageRequest) -> _Found:
        """The unfinished task to which a message was sent; the message itself means nothing."""
        found = self.read(token, params.message.task_id)
        _refuse_push(params)
        if params.message.context_id not in ("", _context_id(found.handle)):
            raise _invalid("The contextId is not that of the task.")
        if found.is_final:
            raise UnsupportedOperationError("The task has ended, so it takes no messages.")
        return found

    def cancel(self, token: str, handle: str) -> _Found:
        """Cancel a task; only its state may be told, as the token may not allow reading."""
        self._service.cancel_investigation(token=token, interface=_INTERFACE, handle=handle)
        cancelled = Investigation(handle=handle, case_id="", refused=None, state="cancelled")
        return self._dated(token, _CREATE, lambda: cancelled)

    def page(self, token: str, params: ListTasksRequest) -> ListTasksResponse:
        """One page of a client's own tasks, the newest change first."""
        size, start = _page_size(params), _page_start(params)
        with store.read_session(self._engine) as session:
            client_id = authorize(session, token=token, interface=_INTERFACE, scope=_READ).client_id
            query = (
                _own_tasks(client_id)
                .where(store.client_requests.c.interface == _INTERFACE)
                .order_by(sa.desc("changed_ms"), store.client_requests.c.run_id.desc())
            )
            wanted = [row for row in session.execute(query) if _is_wanted(row, params)]
            left = [row for row in wanted if start is None or (row.changed_ms, row.run_id) < start]
            tasks = [
                _task(_Found(read_investigation(session, client_id, row.run_id), row.changed_ms))
                for row in left[:size]
            ]
        more = f"{left[size - 1].changed_ms}-{left[size - 1].run_id}" if len(left) > size else ""
        return ListTasksResponse(
            tasks=tasks, next_page_token=more, page_size=size, total_size=len(wanted)
        )

    def _dated(self, token: str, scope: str, ask: Callable[[], Investigation]) -> _Found:
        """What the service gives, with the time at which it came into that state."""
        while True:
            found = ask()
            with store.read_session(self._engine) as session:
                grant = authorize(session, token=token, interface=_INTERFACE, scope=scope)
                query = _own_tasks(grant.client_id).where(
                    store.client_requests.c.run_id == found.handle
                )
                saved = session.execute(query).one()
            if saved.state == found.state:  # else it has moved on in between
                return _Found(found, saved.changed_ms)


# The protocol


class _Handler(RequestHandler):
    """The operations of the protocol. What waits holds no thread, only a timer."""

    def __init__(self, shared: Shared) -> None:
        """Start without any open stream."""
        self._tasks = _Tasks(shared)
        # Threads of its own, so that clients never take all those of the console.
        self._threads = CapacityLimiter(_THREADS)
        # By client. Only the event loop's thread uses it, so it needs no lock.
        self._streams: Counter[str] = Counter()

    async def on_message_send(self, params: SendMessageRequest, context: ServerCallContext) -> Task:
        """Start a case, and wait unless the client does not want to; or look at a task."""
        with _explained("SendMessage"):
            token = _token(context)
            if params.message.task_id:
                await self._run(self._tasks.check, token, _CREATE, _READ)
                return _task(await self._run(self._tasks.written_to, token, params))
            waits = not params.configuration.return_immediately
            if waits:
                await self._run(self._tasks.check, token, _CREATE, _READ)
            case_id = _case_to_start(params)
            message_id = params.message.message_id
            found = await self._run(self._tasks.start, token, message_id, case_id)
            if waits:
                found = await self._wait(context, found)
            return _task(found)

    async def on_message_send_stream(
        self, params: SendMessageRequest, context: ServerCallContext
    ) -> AsyncGenerator[Event]:
        """Start a case or look at a task, and tell what happens to it."""
        with _explained("SendStreamingMessage"):
            token = _token(context)
            client_id = await self._run(self._tasks.check, token, _CREATE, _READ)
            if params.message.task_id:
                found = await self._run(self._tasks.written_to, token, params)
                self._take_place(context, client_id)
            else:
                case_id = _case_to_start(params)
                self._take_place(context, client_id)  # before anything is saved
                message_id = params.message.message_id
                found = await self._run(self._tasks.start, token, message_id, case_id)
            async for event in self._follow(token, found):
                yield event

    async def on_subscribe_to_task(
        self, params: SubscribeToTaskRequest, context: ServerCallContext
    ) -> AsyncGenerator[Event]:
        """Tell what happens to an unfinished task."""
        with _explained("SubscribeToTask"):
            token = _token(context)
            client_id = await self._run(self._tasks.check, token, _READ)
            found = await self._run(self._tasks.read, token, params.id)
            if found.is_final:
                raise UnsupportedOperationError("The task has ended, so nothing will happen to it.")
            self._take_place(context, client_id)
            async for event in self._follow(token, found):
                yield event

    async def on_get_task(self, params: GetTaskRequest, context: ServerCallContext) -> Task:
        """A task as it is now."""
        with _explained("GetTask"):
            return _task(await self._run(self._tasks.read, _token(context), params.id))

    async def on_list_tasks(
        self, params: ListTasksRequest, context: ServerCallContext
    ) -> ListTasksResponse:
        """A page of the client's tasks."""
        with _explained("ListTasks"):
            return await self._run(self._tasks.page, _token(context), params)

    async def on_cancel_task(self, params: CancelTaskRequest, context: ServerCallContext) -> Task:
        """Cancel a task that was not decided yet."""
        with _explained("CancelTask"):
            found = await self._run(self._tasks.cancel, _token(context), params.id)
            return _task(found, state_only=True)

    @override
    async def on_create_task_push_notification_config(
        self, params: TaskPushNotificationConfig, context: ServerCallContext
    ) -> TaskPushNotificationConfig:
        """Not offered: the server never calls an address that a client has chosen."""
        raise PushNotificationNotSupportedError

    @override
    async def on_get_task_push_notification_config(
        self, params: GetTaskPushNotificationConfigRequest, context: ServerCallContext
    ) -> TaskPushNotificationConfig:
        """Not offered."""
        raise PushNotificationNotSupportedError

    @override
    async def on_list_task_push_notification_configs(
        self, params: ListTaskPushNotificationConfigsRequest, context: ServerCallContext
    ) -> ListTaskPushNotificationConfigsResponse:
        """Not offered."""
        raise PushNotificationNotSupportedError

    @override
    async def on_delete_task_push_notification_config(
        self, params: DeleteTaskPushNotificationConfigRequest, context: ServerCallContext
    ) -> None:
        """Not offered."""
        raise PushNotificationNotSupportedError

    @override
    async def on_get_extended_agent_card(
        self, params: GetExtendedAgentCardRequest, context: ServerCallContext
    ) -> AgentCard:
        """Not offered: the public card says all."""
        raise UnsupportedOperationError("There is only the public Agent Card.")

    # Waiting

    async def _run[**P, T](self, work: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
        """Do something that may block in one of our threads."""
        return await to_thread.run_sync(partial(work, *args, **kwargs), limiter=self._threads)

    async def _wait(self, context: ServerCallContext, found: _Found) -> _Found:
        """Look again until nobody or a person has to act, the time is over or nobody listens."""
        deadline = time.monotonic() + SEND_SECONDS
        request: Request = context.state[_REQUEST]
        while not found.is_final and found.state != "in_review":
            left = deadline - time.monotonic()
            if left <= 0 or await request.is_disconnected():
                break
            await asyncio.sleep(min(_POLL_SECONDS, left))
            found = await self._run(self._tasks.read, _token(context), found.handle)
        return found

    async def _follow(self, token: str, found: _Found) -> AsyncGenerator[Event]:
        """The task, and then each new state until the end; every look checks the token."""
        deadline = time.monotonic() + STREAM_SECONDS
        yield _task(found)
        while not found.is_final and (left := deadline - time.monotonic()) > 0:
            await asyncio.sleep(min(_POLL_SECONDS, left))
            told, found = found.state, await self._run(self._tasks.read, token, found.handle)
            if found.state == told:
                continue
            if found.is_completed:
                yield _artifact_event(found)
                await self._run(self._tasks.check, token, _READ)  # that was an event of its own
            yield _status_event(found)

    # Open streams

    def _take_place(self, context: ServerCallContext, client_id: str) -> None:
        """Count a stream until its request is over, or refuse it."""
        if self._streams[client_id] >= MAX_STREAMS:
            raise _TooManyStreams
        self._streams[client_id] += 1
        context.state[_REQUEST].scope[_PLACES].append(client_id)

    def give_back(self, places: list[str]) -> None:
        """Count the streams of a request no more."""
        self._streams.subtract(places)
        for client_id in places:
            if not self._streams[client_id]:
                del self._streams[client_id]


def _token(context: ServerCallContext) -> str:
    """The token of the request, which the gate has put there."""
    token: str = context.state[_REQUEST].scope[TOKEN]
    return token


class _ContextBuilder(DefaultServerCallContextBuilder):
    """Hands the request on to the handler."""

    def build(self, request: Request) -> ServerCallContext:
        """What the SDK needs, and the request."""
        context = super().build(request)
        context.state[_REQUEST] = request
        return context


class _Server:
    """The app behind the gate."""

    def __init__(self, shared: Shared) -> None:
        """Let the SDK read the requests, and answer them ourselves."""
        self._handler = _Handler(shared)
        self._dispatcher = JsonRpcDispatcher(self._handler, context_builder=_ContextBuilder())
        self._app = request_response(self._answer)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Answer one request. However it ends, also if its client has gone, its stream is over."""
        if scope["method"] != "POST":
            await Response(status_code=405, headers={"Allow": "POST"})(scope, receive, send)
            return
        places: list[str] = []
        try:
            await self._app({**scope, _PLACES: places}, receive, send)
        finally:
            self._handler.give_back(places)

    async def _answer(self, request: Request) -> Response:
        """Refuse an ID that no answer could repeat, before anything is done; the SDK does not."""
        if _has_broken_id(await request.body()):
            error = InvalidRequestError("The id has a character that cannot be sent back.")
            return JSONResponse(build_error_response(None, error))
        return await self._dispatcher.handle_requests(request)


def _has_broken_id(body: bytes) -> bool:
    """Whether the ID of a request has half a surrogate pair, which is no text."""
    try:
        number = json.loads(body)["id"]
        if isinstance(number, str):
            number.encode()
    except UnicodeEncodeError:
        return True
    except (ValueError, RecursionError, TypeError, LookupError):
        return False  # no JSON or no ID: the SDK says what is wrong
    return False


def _card(shared: Shared) -> AgentCard:
    """What everyone may know about this server."""
    host = next(host for host in shared.hosts if host.startswith("127.0.0.1:"))
    card = {
        "name": "Refund reconciliation",
        "description": "Finds out why the refund of a cancelled booking does not add up.",
        "version": "1.0.0",
        "capabilities": {"streaming": True},
        "supportedInterfaces": [
            {"url": f"http://{host}{_PATH}", "protocolBinding": "JSONRPC", "protocolVersion": "1.0"}
        ],
        "securitySchemes": {"token": {"httpAuthSecurityScheme": {"scheme": "Bearer"}}},
        "securityRequirements": [{"schemes": {"token": {"list": []}}}],
        "defaultInputModes": ["application/json"],
        "defaultOutputModes": ["application/json"],
        "skills": [
            {
                "id": "investigate-refund",
                "name": "Investigate a refund case",
                "description": (
                    'Send one data part, {"case_id": "..."}. The case is investigated, and a '
                    "correction may be proposed. Only a person can approve it, in the console; "
                    "until then the task is in the state TASK_STATE_AUTH_REQUIRED."
                ),
                "tags": ["refunds", "reconciliation"],
            }
        ],
    }
    made: AgentCard = ParseDict(card, AgentCard())
    return made


def mount(app: FastAPI, shared: Shared) -> AbstractAsyncContextManager[object] | None:
    """Add `/a2a` and the Agent Card to the console; nothing has to run beside them."""
    disable_tracing()  # also if something imported the SDK before us (F-22)
    # The SDK logs what clients send and the texts of errors. We log ours ourselves.
    logging.getLogger("a2a").setLevel(logging.CRITICAL)
    gate = ClientGate(_Server(shared), shared=shared, interface=_INTERFACE)
    app.router.routes.append(Route(_PATH, endpoint=gate, name="a2a"))
    app.router.routes.extend(create_agent_card_routes(_card(shared)))
    return None
