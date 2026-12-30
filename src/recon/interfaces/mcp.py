"""The MCP server at `/mcp`: six tools for outside clients (contract section 7).

Every result is built here from named fields, so that no free text can leave with an object.
`tests/t13_mcp/INTERFACE.md` gives the exact behaviour.
"""

import json
import logging
from collections.abc import Callable, Mapping
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any, Literal

import mcp_types as types
import sqlalchemy as sa
from anyio import CapacityLimiter, to_thread
from fastapi import FastAPI
from mcp.server.context import ServerRequestContext
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPASGIApp, StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from mcp.shared.exceptions import MCPError
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy.orm import Session
from starlette.routing import Route

from recon import store
from recon.clients import Interface, TokenRefused, authorize
from recon.console.app import Shared
from recon.console.middleware import where
from recon.console.reads import read_totals
from recon.domain import FINAL_STATES, Candidate, CaseState
from recon.facts import RefundCase, compute_facts
from recon.generate import DATA_DIR
from recon.interfaces.auth import TOKEN, ClientGate
from recon.permissions import PermissionDenied
from recon.service import ClientLimit, Investigation, LimitReached, Refusal, RequestMismatch

Json = dict[str, Any]
Status = Literal["available", "open", "posted"]

# What the final test found, once for all. It is written by hand from `docs/results/final-test.md`.
VERDICT_FILE: Path = DATA_DIR.parent / "evaluation" / "verdict.json"

_PATH = "/mcp"
_INTERFACE: Interface = "mcp"
_MAX_CHARACTERS = 200
_THREADS = 10

_STATUSES: dict[Status, str] = {
    "available": "The case can be started.",
    "open": "The case is being worked on, so it cannot be started now.",
    "posted": "A correction of the case has been posted, so it cannot be started again.",
}
_REFUSALS: dict[Refusal, str] = {
    "unknown": "Nothing was started: there is no such case.",
    "open": "Nothing was started: the case was already being worked on.",
    "posted": "Nothing was started: a correction of the case had already been posted.",
}
_STATES: dict[CaseState, str] = {
    "queued": "The investigation waits for its turn.",
    "investigating": "The investigation is running.",
    "in_review": "A person must decide the case in the console.",
    "decision_queued": "The case has been decided, and the decision is being carried out.",
    "posted": "The correction was approved and posted.",
    "already_posted": "Nothing was posted: the case had a posted correction already.",
    "closed_match": "The records match, so the case was closed.",
    "closed_no_correction": "The case was closed: no correction is needed.",
    "closed_rejected": "The proposed correction was rejected, and the case was closed.",
    "cancelled": "The investigation was cancelled.",
}
_LIMITS: dict[LimitReached, str] = {
    "active": "This client has too many investigations queued or running.",
    "waiting": "This client has too many investigations that wait for a person.",
    "daily": "This client has reached its limit of model costs for today.",
}

_log = logging.getLogger(__name__)


# Parts


def _statuses(session: Session) -> dict[str, Status]:
    """The cases that are open or posted in the current book; all others are available."""
    book_id = store.current_book(session)
    cases, ledger = store.cases.c, store.ledger.c
    unfinished = sa.select(cases.case_id).where(
        cases.book_id == book_id, cases.state.not_in(sorted(FINAL_STATES))
    )
    posted = sa.select(ledger.case_id).where(ledger.book_id == book_id)
    found: dict[str, Status] = dict.fromkeys(session.scalars(unfinished), "open")
    # As when a case is started, `posted` goes before `open`.
    return found | dict.fromkeys(session.scalars(posted), "posted")


def _candidate(candidate: Candidate) -> Json:
    """A possible correction."""
    return {
        "id": candidate.id,
        "type": candidate.type,
        "record_ids": list(candidate.record_ids),
        "amount_cents": candidate.amount_cents,
        "counterparty": candidate.counterparty,
        "target_record_id": candidate.target_record_id,
    }


def _record_ids(case: RefundCase) -> list[str]:
    """The IDs of a case's records; its notes are not mentioned."""
    records = (
        case.booking,
        case.payment,
        case.fare_rules,
        *case.refunds,
        case.settlement,
        *case.chargebacks,
        *case.linked_bookings,
    )
    return [record.id for record in records]


def _investigation(found: Investigation) -> Json:
    """An investigation, with a sentence about where it stands."""
    if found.refused is not None:
        summary = _REFUSALS[found.refused]
    elif found.state is not None:
        summary = _STATES[found.state]
    else:
        raise ValueError("an investigation is either refused or in a state")
    return {
        "handle": found.handle,
        "case_id": found.case_id,
        "refused": found.refused,
        "state": found.state,
        "candidate": None if found.candidate is None else _candidate(found.candidate),
        "reasons": list(found.reasons),
        "check": found.check,
        "cost_nusd": found.cost_nusd,
        "unknown_costs": found.unknown_costs,
        "summary": summary,
    }


# Tools: each checks the token in the transaction that does the work


def _list_cases(shared: Shared, token: str) -> Json:
    """Every case that is served, and whether it can be started."""
    with store.read_session(shared.engine) as session:
        authorize(session, token=token, interface=_INTERFACE, scope="cases:read")
        statuses = _statuses(session)
    return {
        "cases": [
            {"case_id": case_id, "status": statuses.get(case_id, "available")}
            for case_id in sorted(shared.cases)
        ]
    }


def _get_case(shared: Shared, token: str, *, case_id: str) -> Json:
    """What the records of one case say."""
    with store.read_session(shared.engine) as session:
        authorize(session, token=token, interface=_INTERFACE, scope="cases:read")
        status = _statuses(session).get(case_id, "available")
    case = shared.cases.get(case_id)
    if case is None:
        raise store.NotFound("no such case")
    facts = compute_facts(case)
    if facts.clear_match:
        records = "Its records match."
    else:
        euros = f"EUR {facts.amount_at_stake_cents / 100:.2f}"
        records = f"Possible corrections: {len(facts.candidates)}, with {euros} at stake."
    return {
        "case_id": case.id,
        "status": status,
        "record_ids": _record_ids(case),
        "clear_match": facts.clear_match,
        "amount_at_stake_cents": facts.amount_at_stake_cents,
        "candidates": [_candidate(candidate) for candidate in facts.candidates],
        "summary": f"{_STATUSES[status]} {records}",
    }


def _start_investigation(shared: Shared, token: str, *, case_id: str, request_id: str) -> Json:
    """Start a case, or give what the same request gave before."""
    return _investigation(
        shared.service.start_investigation(
            token=token, interface=_INTERFACE, case_id=case_id, request_key=request_id
        )
    )


def _get_investigation(shared: Shared, token: str, *, handle: str) -> Json:
    """An investigation as it is saved now."""
    return _investigation(
        shared.service.get_investigation(token=token, interface=_INTERFACE, handle=handle)
    )


def _cancel_investigation(shared: Shared, token: str, *, handle: str) -> Json:
    """Cancel an investigation; nothing else is said, since the token may not allow reading."""
    shared.service.cancel_investigation(token=token, interface=_INTERFACE, handle=handle)
    return {"handle": handle, "state": "cancelled"}


class _Verdict(BaseModel):
    """The rule of section 10, applied to the final test, and what that test was."""

    model_config = ConfigDict(strict=True, extra="forbid")

    worth_it: bool
    near_system2: bool
    cheap_enough: bool
    ahead_of_system1: bool
    no_more_wrong: bool
    cases: int
    repeats: int
    model: str
    effort: str
    manifest_hash: str


def _read_verdict() -> _Verdict | None:
    """The saved verdict, or `None` if there is none that can be used."""
    try:
        return _Verdict.model_validate_json(VERDICT_FILE.read_bytes())
    except (OSError, ValidationError):
        return None


def _get_report(shared: Shared, token: str) -> Json:
    """The costs of all live calls, as the console gives them, and the verdict."""
    with store.read_session(shared.engine) as session:
        grant = authorize(session, token=token, interface=_INTERFACE, scope="reports:read")
        owner = f"user:{grant.owner_id}"
        budget = read_totals(session, actor=owner, settings=shared.settings)["budget"]
    cost, unknown = budget["cost_nusd"], budget["unknown_costs"]
    verdict = _read_verdict()
    if verdict is None:
        judged = "There is no verdict yet."
    else:
        was = "was" if verdict.worth_it else "was not"
        judged = (
            f"In the final test on {verdict.cases} cases, using both systems together {was} "
            "worth it."
        )
    return {
        "cost_nusd": cost,
        "unknown_costs": unknown,
        "verdict": None if verdict is None else verdict.model_dump(),
        "summary": (
            f"Live model calls have cost ${cost / 1_000_000_000:.6f}; calls whose cost is unknown: "
            f"{unknown}. {judged}"
        ),
    }


@dataclass(frozen=True)
class _Tool:
    """A tool, and what clients are told about it."""

    run: Callable[..., Json]
    description: str
    arguments: Mapping[str, str] = field(default_factory=dict)  # with their descriptions

    def accepts(self, arguments: Mapping[str, object]) -> bool:
        """Whether these are exactly the arguments that the schema describes."""
        return arguments.keys() == self.arguments.keys() and all(
            isinstance(value, str) and 1 <= len(value) <= _MAX_CHARACTERS
            for value in arguments.values()
        )

    def described(self, name: str) -> types.Tool:
        """The tool as clients see it."""
        limits = {"type": "string", "minLength": 1, "maxLength": _MAX_CHARACTERS}
        return types.Tool(
            name=name,
            description=self.description,
            input_schema={
                "type": "object",
                "properties": {
                    argument: limits | {"description": text}
                    for argument, text in self.arguments.items()
                },
                "required": list(self.arguments),
                "additionalProperties": False,
            },
        )


_HANDLE = {"handle": "The handle that start_investigation gave."}
_TOOLS: dict[str, _Tool] = {
    "list_cases": _Tool(
        _list_cases,
        "List the refund cases and their status: available, open (being worked on) or posted.",
    ),
    "get_case": _Tool(
        _get_case,
        "Get what code found in the records of a refund case: the amount at stake and the "
        "possible corrections.",
        {"case_id": "The ID of a case, from list_cases."},
    ),
    "start_investigation": _Tool(
        _start_investigation,
        "Start the investigation of an available case. Returns a handle at once; follow it with "
        "get_investigation. The same request_id gives the same investigation again. Only a "
        "person can approve a correction.",
        {
            "case_id": "The ID of a case, from list_cases.",
            "request_id": "A new ID of your choice for each investigation; reuse it to try again.",
        },
    ),
    "get_investigation": _Tool(
        _get_investigation,
        "Get the present state of an investigation that this client started, with the proposed "
        "correction and the cost. Does not wait.",
        _HANDLE,
    ),
    "cancel_investigation": _Tool(
        _cancel_investigation,
        "Cancel an investigation that this client started, unless it was decided or has ended.",
        _HANDLE,
    ),
    "get_report": _Tool(
        _get_report,
        "Get the total cost of the live model calls of everyone, and the evaluation's verdict.",
    ),
}


# Calling


def _problem(code: str, message: str, **more: str) -> Json:
    """An error in the shape of the console's."""
    return {"error": {"code": code, "message": message, **more}}


def _explain(name: str, error: Exception) -> Json:
    """What a client may know about an error; the text of an unexpected one could be anything."""
    match error:
        case TokenRefused():
            return _problem("token", str(error))
        case PermissionDenied():
            return _problem(error.code, str(error))
        case store.NotFound():
            return _problem("not_found", "There is no case or investigation with this ID.")
        case store.StateConflict():
            message = "This is not possible any more in the state of the investigation."
            return _problem("conflict", message, state=error.state)
        case ClientLimit():
            return _problem("limit", _LIMITS[error.limit], limit=error.limit)
        case RequestMismatch():
            message = "This request_id was already used for another case."
            return _problem("request_mismatch", message)
    _log.error("the tool %s failed (%s)", name, where(error))
    return _problem("internal", "Something unexpected went wrong.")


def _call(shared: Shared, token: str, name: str, arguments: Mapping[str, object]) -> Json:
    """The result of a tool that exists, or its error."""
    tool = _TOOLS[name]
    if not tool.accepts(arguments):
        expected = ", ".join(tool.arguments) or "none"
        message = f"The arguments are not as described. Expected: {expected}."
        return _problem("invalid", message)
    try:
        return tool.run(shared, token, **arguments)
    except Exception as error:
        return _explain(name, error)


def _make_server(shared: Shared) -> Server[Any]:
    """The MCP server with its tools and nothing else."""
    # Threads of its own, so that waiting tools never take all those of the console.
    threads = CapacityLimiter(_THREADS)

    async def list_tools(
        _context: ServerRequestContext[Any, Any], _params: types.PaginatedRequestParams | None
    ) -> types.ListToolsResult:
        return types.ListToolsResult(tools=[tool.described(name) for name, tool in _TOOLS.items()])

    async def call_tool(
        context: ServerRequestContext[Any, Any], params: types.CallToolRequestParams
    ) -> types.CallToolResult:
        if params.name not in _TOOLS:
            raise MCPError(types.INVALID_PARAMS, "There is no such tool.")
        if context.request is None:
            raise RuntimeError("a tool was called without an HTTP request")
        token: str = context.request.scope[TOKEN]
        call = partial(_call, shared, token, params.name, params.arguments or {})
        body = await to_thread.run_sync(call, limiter=threads)
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=json.dumps(body))],
            structured_content=body,
            is_error="error" in body,
        )

    server: Server[Any] = Server(
        "refund-reconciliation", on_list_tools=list_tools, on_call_tool=call_tool
    )
    # Only the SDK's tracing is in there: it would take the caller's trace as the parent (F-22).
    server.middleware.clear()
    return server


def mount(app: FastAPI, shared: Shared) -> AbstractAsyncContextManager[object]:
    """Add `/mcp` to the console; what is returned must be entered while the app runs."""
    manager = StreamableHTTPSessionManager(
        _make_server(shared),
        json_response=True,
        stateless=True,
        security_settings=TransportSecuritySettings(
            allowed_hosts=sorted(shared.hosts),
            allowed_origins=[f"http://{host}" for host in sorted(shared.hosts)],
        ),
    )
    gate = ClientGate(StreamableHTTPASGIApp(manager), shared=shared, interface=_INTERFACE)
    app.router.routes.append(Route(_PATH, endpoint=gate, name="mcp"))
    return manager.run()
