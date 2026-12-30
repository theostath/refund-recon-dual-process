"""The console's JSON answers, and the one shape in which every refusal and error is given."""

import json

from fastapi import FastAPI
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import Response

from recon import store
from recon.models import InvalidCall
from recon.permissions import PermissionDenied
from recon.service import QuestionsOff
from recon.supervisor import NoWorker, WorkerFailed


class Answer(JSONResponse):
    """A JSON answer in ASCII, so that even half a surrogate pair in a model's text can be sent."""

    def render(self, content: object) -> bytes:
        """Write the content."""
        return json.dumps(content, allow_nan=False, separators=(",", ":")).encode("ascii")


class InvalidRequest(Exception):
    """The request makes no sense; the message is for a person and never repeats what was sent."""


def problem(status: int, code: str, message: str, *, state: str | None = None) -> Answer:
    """An error with its code and a sentence for the page."""
    error = {"code": code, "message": message}
    if state is not None:
        error["state"] = state
    return Answer({"error": error}, status)


def below_api(path: str) -> bool:
    """Whether a path belongs to the API."""
    return path == "/api" or path.startswith("/api/")


# Handlers


async def _http(request: Request, error: HTTPException) -> Response:
    """What the framework refuses: no such path or method, or a body that it cannot read."""
    if not below_api(request.url.path):
        return await http_exception_handler(request, error)
    if error.status_code == 404:
        return problem(404, "not_found", "There is nothing at this address.")
    if error.status_code == 405:
        answer = problem(405, "method", "This address does not take this kind of request.")
        answer.headers.update(error.headers or {})
        return answer
    return problem(422, "invalid", "The request cannot be read.")


async def _validation(_request: Request, error: RequestValidationError) -> Answer:
    """Name the fields that are wrong, but nothing that was sent: it could be a password."""
    fields = []
    for found in error.errors():
        names = [part for part in found["loc"][1:] if isinstance(part, str)]
        if found["type"] == "extra_forbidden":
            fields.append("an unknown field")  # its name was sent too
        else:
            fields.append(names[0] if names else "the body")
    wrong = ", ".join(dict.fromkeys(fields))
    return problem(422, "invalid", f"Missing or not as expected: {wrong}.")


async def _invalid_request(_request: Request, error: InvalidRequest) -> Answer:
    """What only the console can tell is wrong."""
    return problem(422, "invalid", str(error))


async def _invalid_call(_request: Request, _error: InvalidCall) -> Answer:
    """A model or an effort that is not offered."""
    return problem(422, "invalid", "This model or this effort cannot be chosen.")


async def _invalid_decision(_request: Request, _error: store.InvalidDecision) -> Answer:
    """A decision for a candidate that the case does not have."""
    return problem(422, "invalid", "The case has no such correction to approve or to choose.")


async def _denied(_request: Request, error: PermissionDenied) -> Answer:
    """A refusal, with the reason that the permission rules give."""
    return problem(403, error.code, str(error))


async def _not_found(_request: Request, _error: store.NotFound) -> Answer:
    """An ID that nothing has."""
    return problem(404, "not_found", "There is no run, case or review item with this ID.")


async def _conflict(_request: Request, error: store.StateConflict) -> Answer:
    """The case has moved on."""
    state = error.state.replace("_", " ")
    message = f'This is not possible any more: the state of the case is now "{state}".'
    return problem(409, "conflict", message, state=error.state)


async def _question_open(_request: Request, _error: store.QuestionOpen) -> Answer:
    """One question at a time."""
    return problem(409, "question_open", "Your last question has no answer yet.")


async def _questions_off(_request: Request, _error: QuestionsOff) -> Answer:
    """Saved answers have none to a new question."""
    return problem(409, "replay", "A replay shows saved answers, so no question can be asked.")


async def _question_limit(_request: Request, error: store.QuestionLimit) -> Answer:
    """No more questions about this case, or today."""
    about = "about this case" if error.limit == "case" else "today"
    return problem(429, "question_limit", f"You cannot ask any more questions {about}.")


async def _no_worker(_request: Request, _error: NoWorker) -> Answer:
    """Nothing to kill."""
    return problem(409, "no_worker", "No worker is running.")


async def _worker_failed(_request: Request, error: WorkerFailed) -> Answer:
    """A worker that did not start."""
    return problem(503, "worker_failed", f"The worker did not start: {error}")


def add_handlers(app: FastAPI) -> None:
    """Give every known error its answer; the middleware answers for the unknown ones."""
    app.exception_handler(HTTPException)(_http)
    app.exception_handler(RequestValidationError)(_validation)
    app.exception_handler(InvalidRequest)(_invalid_request)
    app.exception_handler(InvalidCall)(_invalid_call)
    app.exception_handler(store.InvalidDecision)(_invalid_decision)
    app.exception_handler(PermissionDenied)(_denied)
    app.exception_handler(store.NotFound)(_not_found)
    app.exception_handler(store.StateConflict)(_conflict)
    app.exception_handler(store.QuestionOpen)(_question_open)
    app.exception_handler(store.QuestionLimit)(_question_limit)
    app.exception_handler(QuestionsOff)(_questions_off)
    app.exception_handler(NoWorker)(_no_worker)
    app.exception_handler(WorkerFailed)(_worker_failed)
