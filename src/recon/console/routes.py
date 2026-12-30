"""The console's own routes: the page, its files and the API of `tests/t12_console/INTERFACE.md`."""

from collections.abc import Collection, Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Annotated, Any, Literal, get_args

import sqlalchemy as sa
from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import Response

from recon import store
from recon.config import Settings
from recon.console import reads
from recon.console.errors import Answer, InvalidRequest, problem
from recon.console.middleware import COOKIE, SIGN_IN, VISITOR, Visitor
from recon.demo_report import problem_text
from recon.domain import Decision
from recon.facts import RefundCase
from recon.identity import SignInRefused, User, sign_in, sign_out
from recon.models import SYSTEM2_MODELS
from recon.outbox import delivery
from recon.permissions import Action, require, role_allows
from recon.service import Service
from recon.supervisor import Supervisor
from recon.telemetry import Telemetry, read_status
from recon.workflows import LEDGER_CRASH_POINT, MODEL_CRASH_POINTS

STATIC = Path(__file__).with_name("static")
# By suffix and not from the machine: Windows reads its types from the registry.
_TYPES = {".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml"}
_MAX_ID = 2**63 - 1  # SQLite's largest integer

router = APIRouter()


@dataclass
class Console:
    """What the routes work with; the lifespan sets `telemetry`."""

    settings: Settings
    service: Service
    engine: sa.Engine
    supervisor: Supervisor
    cases: Mapping[str, RefundCase]
    steps: reads.Steps
    clear_cases: Sequence[str]  # their records agree, so no model is asked
    saved_cases: Collection[str] | None  # replay has answers for them; `None` if unknown
    telemetry: Telemetry | None = None


async def _console(request: Request) -> Console:
    """The console of the app that was asked."""
    console: Console = request.app.state.console
    return console


async def _visitor(request: Request) -> Visitor:
    """Who is signed in; the middleware has let nobody else through."""
    visitor: Visitor = request.scope[VISITOR]
    return visitor


Here = Annotated[Console, Depends(_console)]
Who = Annotated[Visitor, Depends(_visitor)]


# Requests


class _Body(BaseModel):
    """A request body; unknown fields are errors."""

    model_config = ConfigDict(extra="forbid")


class Nothing(_Body):
    """The body of a route without fields."""


class Credentials(_Body):
    """A name and a password."""

    username: str
    password: str = Field(repr=False)


class RunRequest(_Body):
    """What to start; `None` is every case, or the default."""

    case_ids: Annotated[list[str], Field(min_length=1)] | None = None
    model: str | None = None
    effort: str | None = None


class QuestionRequest(_Body):
    """A question about a case, as it is typed."""

    question: str = Field(repr=False)


class CrashPointRequest(_Body):
    """Where the worker shall end itself."""

    name: str
    case_id: str
    system: Literal["system1", "system2"] | None = None


# The page


@router.get("/")
def page() -> Response:
    """The page, if it was built in."""
    try:
        content = (STATIC / "index.html").read_bytes()
    except FileNotFoundError:
        raise HTTPException(404) from None
    return Response(content, media_type="text/html")


@router.get("/static/{path:path}")
def static_file(path: str) -> Response:
    """A script, style or picture of the page."""
    # Looked up among the files that are there, so that no path can lead out of the folder.
    files = {file.relative_to(STATIC).as_posix(): file for file in STATIC.rglob("*")}
    file = files.get(path)
    if file is None or file.suffix not in _TYPES or not file.is_file():
        raise HTTPException(404)
    return Response(file.read_bytes(), media_type=_TYPES[file.suffix])


# Signing in


def _me(user: User) -> dict[str, Any]:
    """A person and what the role allows."""
    return {
        "user": {"id": f"user:{user.id}", "name": user.username},
        "role": user.role,
        "can": sorted(action for action in get_args(Action) if role_allows(action, user.role)),
    }


@router.post(SIGN_IN)
def post_sign_in(here: Here, body: Credentials) -> Answer:
    """Check a password and set the cookie of a new session."""
    with store.write_session(here.engine) as session:
        found = sign_in(session, username=body.username, password=body.password)
    if isinstance(found, SignInRefused):
        return problem(401, "refused", found.message)
    answer = Answer(_me(found.user))
    # Not `Secure`: the console is plain HTTP on the loopback address.
    answer.set_cookie(COOKIE, found.token, path="/", httponly=True, samesite="strict")
    return answer


@router.post("/api/sign-out")
def post_sign_out(here: Here, who: Who, _body: Nothing) -> Answer:
    """End this session."""
    with store.write_session(here.engine) as session:
        sign_out(session, token=who.token)
    answer = Answer({})
    answer.delete_cookie(COOKIE, path="/", httponly=True, samesite="strict")
    return answer


@router.get("/api/me")
def get_me(who: Who) -> Answer:
    """Who is signed in."""
    return Answer(_me(who.user))


# Reading


@router.get("/api/options")
def get_options(here: Here, who: Who) -> Answer:
    """What a run can be started with."""
    with store.read_session(here.engine) as session:
        require(session, actor=who.actor, action="view")
    system2 = here.settings.system2
    saved = None
    if here.settings.model_mode == "replay" and here.saved_cases is not None:
        saved = [name for name in here.cases if name in here.saved_cases]
    points = [{"name": name, "systems": ["system1", "system2"]} for name in MODEL_CRASH_POINTS]
    return Answer(
        {
            "mode": here.settings.model_mode,
            "models": [
                {
                    "id": name,
                    "provider": model.provider,
                    "default": name == system2.model,
                    "efforts": model.efforts,
                    "case_limit_nusd": model.case_cost_nusd,
                    "input_nusd_per_token": model.price.input_nusd,
                    "output_nusd_per_token": model.price.output_nusd,
                }
                for name, model in SYSTEM2_MODELS.items()
            ],
            "default_effort": system2.effort,
            "crash_points": [*points, {"name": LEDGER_CRASH_POINT, "systems": []}],
            "case_ids": list(here.cases),
            "clear_case_ids": list(here.clear_cases),
            "saved_case_ids": saved,
        }
    )


@router.get("/api/summary")
def get_summary(here: Here, who: Who) -> Answer:
    """Totals, the worker and telemetry."""
    with store.read_session(here.engine) as session:
        totals = reads.read_totals(session, actor=who.actor, settings=here.settings)
    if here.telemetry is None:
        raise RuntimeError("the console has not started")
    status = asdict(read_status(here.telemetry.engine))
    if status["last_error"] is not None:
        status["last_error"] = problem_text(status["last_error"])
    return Answer(
        {
            **totals,
            "worker": {"process_id": here.supervisor.running()},
            "telemetry": {"delivery": delivery(here.settings), **status},
        }
    )


@router.get("/api/runs")
def get_runs(here: Here, who: Who) -> Answer:
    """The newest runs."""
    with store.read_session(here.engine) as session:
        return Answer(reads.list_runs(session, actor=who.actor))


@router.get("/api/cases")
def get_cases(here: Here, who: Who, run: str | None = None, waiting: bool = False) -> Answer:
    """The cases of a run, or all that wait for a person."""
    if run is not None and waiting:
        raise InvalidRequest("Ask for one run or for all that waits, not for both.")
    with store.read_session(here.engine) as session:
        found = reads.list_cases(session, actor=who.actor, run_id=run, waiting=waiting)
    return Answer(found)


@router.get("/api/runs/{run_id}/cases/{case_id}")
def get_case(here: Here, who: Who, run_id: str, case_id: str) -> Answer:
    """Everything about a case."""
    with store.read_session(here.engine) as session:
        found = reads.read_case(
            session,
            actor=who.actor,
            run_id=run_id,
            case_id=case_id,
            refund_case=here.cases.get(case_id),
        )
    here.steps.add_to(found)
    return Answer(found)


@router.get("/api/runs/{run_id}/cases/{case_id}/questions")
def get_questions(here: Here, who: Who, run_id: str, case_id: str) -> Answer:
    """One's own questions about a case."""
    with store.read_session(here.engine) as session:
        found = reads.read_questions(
            session, actor=who.actor, run_id=run_id, case_id=case_id, settings=here.settings
        )
    return Answer(found)


@router.get("/api/audit")
def get_audit(
    here: Here,
    who: Who,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
    before: Annotated[int | None, Query(ge=0, le=_MAX_ID)] = None,
) -> Answer:
    """A page of the audit log."""
    with store.read_session(here.engine) as session:
        return Answer(reads.read_log(session, actor=who.actor, limit=limit, before=before))


# Changing


@router.post("/api/runs")
def post_run(here: Here, who: Who, body: RunRequest) -> Answer:
    """Start a run."""
    started = here.service.start_run(
        actor=who.actor, case_ids=body.case_ids, model=body.model, effort=body.effort
    )
    return Answer(asdict(started))


@router.post("/api/runs/{run_id}/cases/{case_id}/cancel")
def post_cancel(here: Here, who: Who, run_id: str, case_id: str, _body: Nothing) -> Answer:
    """Cancel a case."""
    here.service.cancel_case(actor=who.actor, run_id=run_id, case_id=case_id)
    return Answer({"state": "cancelled"})


@router.post("/api/runs/{run_id}/cases/{case_id}/questions")
def post_question(here: Here, who: Who, run_id: str, case_id: str, body: QuestionRequest) -> Answer:
    """Ask about a case; the worker answers."""
    try:
        question_id = here.service.ask_question(
            actor=who.actor, run_id=run_id, case_id=case_id, question=body.question
        )
    except ValueError:  # the message is ours, because another could repeat the question
        most = here.settings.questions.max_chars
        raise InvalidRequest(f"A question has 1 to {most} characters.") from None
    return Answer({"id": question_id})


@router.post("/api/reviews/{review_item_id}/decision")
def post_decision(here: Here, who: Who, review_item_id: str, body: Decision) -> Answer:
    """Decide what waits for a person."""
    here.service.decide(actor=who.actor, review_item_id=review_item_id, decision=body)
    return Answer({"state": "decision_queued"})


@router.post("/api/books")
def post_book(here: Here, who: Who, _body: Nothing) -> Answer:
    """Open a new book."""
    return Answer({"book_id": here.service.open_book(actor=who.actor)})


@router.post("/api/crash-points")
def post_crash_point(here: Here, who: Who, body: CrashPointRequest) -> Answer:
    """Arm a crash point."""
    try:
        here.service.arm_crash_point(
            actor=who.actor, name=body.name, case_id=body.case_id, system=body.system
        )
    except ValueError:
        raise InvalidRequest("There is no such crash point for this system.") from None
    return Answer({})


# The worker


def _require(here: Console, who: Visitor, action: Action) -> None:
    """Refuse the person unless the role allows the action now."""
    with store.read_session(here.engine) as session:
        require(session, actor=who.actor, action=action)


def _note(here: Console, who: Visitor, action: str, process_id: int) -> None:
    """Write to the audit log what a person has done to a worker."""
    with store.write_session(here.engine) as session:
        store.write_audit(session, actor=who.actor, action=action, target=f"worker:{process_id}")


@router.post("/api/worker/kill")
def post_kill(here: Here, who: Who, _body: Nothing) -> Answer:
    """End the worker at once."""
    _require(here, who, "kill_worker")
    process_id = here.supervisor.kill()
    _note(here, who, "worker.kill", process_id)
    return Answer({"process_id": process_id})


@router.post("/api/worker/restart")
def post_restart(here: Here, who: Who, _body: Nothing) -> Answer:
    """Start a worker if none runs."""
    _require(here, who, "restart_worker")
    # No transaction is open here: a worker that starts needs the write lock itself.
    started = here.supervisor.start()
    if started.new:
        _note(here, who, "worker.restart", started.process_id)
    return Answer({"process_id": started.process_id, "started": started.new})
