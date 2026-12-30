"""Model access: the only place where a provider is called and money is spent.

Every call is one attempt row, saved with its reserve before the request leaves and completed
afterwards. `tests/t05_models/INTERFACE.md` gives the exact behaviour; section numbers refer to
`specs/contract-refund-reconciliation.md`.
"""

import hashlib
import json
import os
import ssl
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, cast

import httpx2
import openai
import sqlalchemy as sa
import truststore
import typesafe_sdk
from pydantic import BaseModel, SecretStr, ValidationError
from pydantic_core import to_json
from typesafe_sdk import Choice, ChoiceAnswer, Noul

from recon import store
from recon._providers import (
    OPENROUTER,
    TYPESAFE,
    BadResponse,
    CallTooSlow,
    TimedTransport,
    Usage,
    as_json_value,
    assistant_message,
    jev_answers,
    providers_reason,
    read_tool_calls,
    read_usage,
    strict_schema,
    stripped_key,
    usable_key,
)
from recon._providers import ToolCall as ToolCall
from recon.config import RunSnapshot, System2Settings
from recon.domain import QUESTION

CrashPoint = Literal["mid_model_call", "after_response_before_save"]
LimitName = Literal["budget", "case", "client_day", "questions"]
OutputReason = Literal["cut_off", "schema"]
Outcome = Literal["answered", "timeout", "http_error", "broken_answer", "no_answer"]

_TYPESAFE_URL = "https://api.typesafe.ai"
_OPENROUTER_URL = "https://openrouter.ai/api/v1"
_DAY_SECONDS = 86_400
_ERROR_CHARS = 500
_TIME_WAIT_MS = 1_000  # the longest that a paid answer waits for its time to be saved
_TIMEOUTS = (CallTooSlow, openai.APITimeoutError, typesafe_sdk.TypeSafeAPITimeoutError)


# The catalogue (§4, "Choosing the System 2 model")


@dataclass(frozen=True)
class Price:
    """List price in nano-dollars for each token."""

    input_nusd: int
    output_nusd: int


@dataclass(frozen=True)
class System2Model:
    """One System 2 model that a run can use."""

    provider: str
    price: Price
    case_cost_nusd: int
    efforts: tuple[str, ...]


_EFFORTS = ("low", "high")

SYSTEM2_MODELS: dict[str, System2Model] = {
    "anthropic/claude-haiku-5.5": System2Model("anthropic", Price(100, 500), 50_000_000, _EFFORTS),
    "mistralai/mistral-5-flash": System2Model("mistral/zdr", Price(105, 300), 50_000_000, _EFFORTS),
    "openai/gpt-6.1-terra": System2Model("openai", Price(1_000, 5_000), 150_000_000, _EFFORTS),
    "anthropic/claude-sonnet-5.6": System2Model(
        "anthropic", Price(2_000, 10_000), 300_000_000, _EFFORTS
    ),
}
SYSTEM1_PRICES: dict[str, Price] = {"jev-1.16.0": Price(42, 0)}
INPUT_ALLOWANCE_TOKENS = 500
MAX_REQUEST_BYTES = 100_000


# Errors


class ModelError(Exception):
    """Base of the model errors. All survive pickling, which DBOS uses to save them."""

    retryable: bool = False


class ProviderError(ModelError):
    """The provider failed or refused."""

    def __init__(self, message: str, provider: str, status: int | None) -> None:
        """Keep the provider and the status; the status decides whether to retry."""
        super().__init__(message)
        self.provider = provider
        self.status = status
        self.retryable = status is None or status < 300 or status in (408, 429) or status >= 500

    def __reduce__(self) -> tuple[type["ProviderError"], tuple[str, str, int | None]]:
        """Rebuild with all arguments."""
        return type(self), (str(self), self.provider, self.status)


class ProviderPaused(ModelError):
    """Too many failures in a row; the provider is not called for a while."""

    retryable = True

    def __init__(self, provider: str, retry_after_seconds: float) -> None:
        """Keep the provider and the time left."""
        super().__init__(f"{provider} is paused for {retry_after_seconds:.0f} more seconds")
        self.provider = provider
        self.retry_after_seconds = retry_after_seconds

    def __reduce__(self) -> tuple[type["ProviderPaused"], tuple[str, float]]:
        """Rebuild with both arguments."""
        return type(self), (self.provider, self.retry_after_seconds)


class LimitExceeded(ModelError):
    """The attempt's reserve would take spending over a limit."""

    def __init__(self, limit: LimitName) -> None:
        """Keep the limit's name."""
        super().__init__(f"the {limit} limit would be exceeded")
        self.limit: LimitName = limit

    def __reduce__(self) -> tuple[type["LimitExceeded"], tuple[LimitName]]:
        """Rebuild with the limit."""
        return type(self), (self.limit,)


class InvalidOutput(ModelError):
    """The answer is cut off or does not match the output schema. Its attempt is paid."""

    def __init__(self, reason: OutputReason, message: dict[str, Any], attempt_id: str) -> None:
        """Keep the reason, the assistant message and the attempt."""
        what = "is cut off" if reason == "cut_off" else "does not match the output schema"
        super().__init__(f"the answer {what} (attempt {attempt_id})")
        self.reason: OutputReason = reason
        self.message = message
        self.attempt_id = attempt_id

    def __reduce__(
        self,
    ) -> tuple[type["InvalidOutput"], tuple[OutputReason, dict[str, Any], str]]:
        """Rebuild with all arguments."""
        return type(self), (self.reason, self.message, self.attempt_id)


class UnknownRequest(ModelError):
    """Replay has no recording of this request."""

    def __init__(self, request_hash: str, repeat: int) -> None:
        """Keep the hash and the repeat number."""
        super().__init__(f"no recording for request {request_hash}, repeat {repeat}")
        self.request_hash = request_hash
        self.repeat = repeat

    def __reduce__(self) -> tuple[type["UnknownRequest"], tuple[str, int]]:
        """Rebuild with both arguments."""
        return type(self), (self.request_hash, self.repeat)


class InvalidCall(ModelError):
    """The call cannot be made as asked."""


class RequestTooLarge(InvalidCall):
    """The request is over `MAX_REQUEST_BYTES`."""


# Calls and answers


@dataclass(frozen=True, kw_only=True)
class Call:
    """Who is asking, with the call key of §4 and the run's settings."""

    workflow_id: str
    purpose: str
    settings: RunSnapshot
    turn: int = 0
    revision: int = 0
    output_try: int = 0
    repeat: int = 0
    run_id: str | None = None
    case_id: str | None = None
    client_id: str | None = None


@dataclass(frozen=True)
class System1Answer:
    """Jev's answers, by question name."""

    attempt_id: str
    request_hash: str
    reused: bool
    choices: Mapping[str, ChoiceAnswer]
    yes_no: Mapping[str, float]


@dataclass(frozen=True)
class System2Answer:
    """The assistant message, with its tool calls or its parsed output."""

    attempt_id: str
    request_hash: str
    reused: bool
    message: dict[str, Any]
    tool_calls: tuple[ToolCall, ...]
    output: BaseModel | None


def choose_system2(snapshot: RunSnapshot, model: str, effort: str | None = None) -> RunSnapshot:
    """The snapshot with `model`, its provider and its case limit, and the given effort."""
    entry = _catalogued(model)
    chosen = snapshot.system2.effort if effort is None else effort
    _offered(entry, chosen)
    system2 = snapshot.system2.model_copy(
        update={
            "model": model,
            "effort": chosen,
            "provider": entry.provider,
            "case_cost_nusd": entry.case_cost_nusd,
        }
    )
    return snapshot.model_copy(update={"system2": system2})


def _catalogued(model: str) -> System2Model:
    """The catalogue's entry for a model, or `InvalidCall` naming the allowed ones."""
    if model not in SYSTEM2_MODELS:
        allowed = ", ".join(SYSTEM2_MODELS)
        raise InvalidCall(f"unknown System 2 model {model!r}; choose one of {allowed}")
    return SYSTEM2_MODELS[model]


def _offered(entry: System2Model, effort: str) -> None:
    """Refuse an effort that the model does not offer."""
    if effort not in entry.efforts:
        allowed = ", ".join(entry.efforts)
        raise InvalidCall(f"effort {effort!r} is not offered; choose one of {allowed}")


# Requests


@dataclass(frozen=True)
class _Request:
    """One request, ready to be hashed, reserved for and sent."""

    provider: str
    model: str
    price: Price
    content: bytes  # the body as the SDK sends it
    max_tokens: int

    @property
    def request_hash(self) -> str:
        """Depends on the provider and the body only."""
        return hashlib.sha256(self.provider.encode() + b"\n" + self.content).hexdigest()

    @property
    def reserve_nusd(self) -> int:
        """The most this request is expected to cost, at list price."""
        tokens = len(self.content) + INPUT_ALLOWANCE_TOKENS
        return tokens * self.price.input_nusd + self.max_tokens * self.price.output_nusd


def _with_cache_marker(messages: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """The messages with the end of the system prompt marked, up to which Claude caches.

    The cache also holds the tools, which come before it. Nothing about a case is in either.
    """
    first = messages[0] if messages else {}
    if first.get("role") != "system" or not isinstance(first["content"], str):
        return list(messages)
    part = {"type": "text", "text": first["content"], "cache_control": {"type": "ephemeral"}}
    return [first | {"content": [part]}, *messages[1:]]


def _within_size(content: bytes) -> bytes:
    """Refuse a body above the size at which some prices rise."""
    if len(content) > MAX_REQUEST_BYTES:
        raise RequestTooLarge(
            f"the request is {len(content)} bytes; the most is {MAX_REQUEST_BYTES}"
        )
    return content


def system1_request(
    model: str, state: str | Mapping[str, Any] | Sequence[Any], questions: Mapping[str, Any]
) -> _Request:
    """The request that `ask_system1` sends; its reserve is known before anything is asked."""
    price = SYSTEM1_PRICES.get(model)
    if price is None:
        raise InvalidCall(f"System 1 model {model!r} has no price")
    if not questions:
        raise InvalidCall("there are no questions")
    for name, question in questions.items():
        if not isinstance(question, Choice | Noul) or (
            isinstance(question, Choice) and not question.criteria
        ):
            raise InvalidCall(f"question {name!r} is not a usable Choice or Noul")
    try:
        content = to_json(
            {"state": state, "model": model, "questions": dict(questions)},
            fallback=as_json_value,
            inf_nan_mode="strings",
        )
    except (TypeError, ValueError):
        raise InvalidCall("the request cannot be written as JSON") from None
    return _Request(TYPESAFE, model, price, _within_size(content), max_tokens=0)


def system2_request(
    settings: System2Settings,
    *,
    messages: Sequence[Mapping[str, Any]],
    output_schema: type[BaseModel],
) -> _Request:
    """The request that `ask_system2` sends without tools; its reserve is known before."""
    return _system2_request(settings, _system2_body(settings, messages, output_schema))


def _system2_body(
    settings: System2Settings,
    messages: Sequence[Mapping[str, Any]],
    output_schema: type[BaseModel],
    *,
    tools: Sequence[Mapping[str, Any]] = (),
    allow_tools: bool = True,
) -> dict[str, Any]:
    """The body of a request to a System 2 model."""
    entry = _catalogued(settings.model)
    if settings.provider != entry.provider:
        raise InvalidCall(f"{settings.model} is served by {entry.provider} only")
    _offered(entry, settings.effort)
    sent = [dict(message) for message in messages]
    if entry.provider == "anthropic":
        sent = _with_cache_marker(sent)
    body: dict[str, Any] = {
        "model": settings.model,
        "messages": sent,
        "max_tokens": settings.max_tokens,
        "reasoning": {"effort": settings.effort},
        "provider": {
            "order": [entry.provider],
            "allow_fallbacks": False,
            "require_parameters": True,
            "max_price": {  # dollars for a million tokens
                "prompt": entry.price.input_nusd / 1_000,
                "completion": entry.price.output_nusd / 1_000,
            },
        },
        "service_tier": "default",
        "response_format": strict_schema(output_schema),
    }
    if tools:
        body["tools"] = [dict(tool) for tool in tools]
        if not allow_tools:
            body["tool_choice"] = "none"
    return body


def _system2_request(settings: System2Settings, body: Mapping[str, Any]) -> _Request:
    """The body as it is hashed, reserved for and sent."""
    try:
        # The same settings as the SDK's own encoder, so these are the bytes it sends.
        content = json.dumps(
            body, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ).encode()
    except (TypeError, ValueError):
        raise InvalidCall("the request cannot be written as JSON") from None
    price = _catalogued(settings.model).price
    return _Request(OPENROUTER, settings.model, price, _within_size(content), settings.max_tokens)


# Access


class ModelAccess:
    """Asks System 1 and System 2, and keeps the account of it. One serves a whole process."""

    def __init__(
        self,
        engine: sa.Engine,
        *,
        budget: Callable[[], int],
        typesafe_api_key: SecretStr | None = None,
        openrouter_api_key: SecretStr | None = None,
        client_daily_nusd: int = 250_000_000,
        questions_nusd: int = 500_000_000,
        recordings: Path | None = None,
        record: bool = False,
        replay_delay_seconds: float = 0,
        transport: httpx2.BaseTransport | None = None,
        clock: Callable[[], float] = time.time,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        crash: Callable[[CrashPoint, Call], None] = lambda _point, _call: None,
    ) -> None:
        """Build the SDK clients; nothing is sent until a question is asked."""
        if record and recordings is None:
            raise ValueError("record=True needs a folder of recordings")
        self._engine = engine
        self._budget = budget
        self._client_daily_nusd = client_daily_nusd
        self._questions_nusd = questions_nusd
        self._recordings = recordings
        self._record = record
        self._replay_delay_seconds = replay_delay_seconds
        self._clock = clock
        self._monotonic = monotonic
        self._sleep = sleep
        self._crash = crash
        self._lock = threading.Lock()
        self._failures: dict[str, int] = {}
        self._paused_until: dict[str, float] = {}

        if transport is None:
            context = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            transport = httpx2.HTTPTransport(verify=context)
        keys = {
            TYPESAFE: stripped_key(typesafe_api_key),
            OPENROUTER: stripped_key(openrouter_api_key),
        }
        self._secrets = [key for key in keys.values() if key]
        usable = {name: key for name, key in keys.items() if key and usable_key(key)}
        self._http = httpx2.Client(transport=TimedTransport(transport, monotonic), trust_env=False)
        # Base URLs, models and headers are given so that no SDK takes them from the environment.
        self._typesafe: typesafe_sdk.TypeSafeClient | None = None
        if TYPESAFE in usable:
            self._typesafe = typesafe_sdk.TypeSafeClient(
                api_key=usable[TYPESAFE],
                base_url=_TYPESAFE_URL,
                retry=typesafe_sdk.RetryPolicy(max_retries=0),
                http_client=self._http,
                compression=False,  # the reserve counts the bytes that are sent
            )
        self._openrouter: openai.OpenAI | None = None
        if OPENROUTER in usable:
            omitted = {"OpenAI-Organization": openai.Omit(), "OpenAI-Project": openai.Omit()}
            self._openrouter = openai.OpenAI(
                api_key=usable[OPENROUTER],
                base_url=_OPENROUTER_URL,
                max_retries=0,
                http_client=self._http,
                default_headers=cast(Mapping[str, str], omitted),
            )

    def close(self) -> None:
        """Release the network connections. The engine stays open."""
        self._http.close()

    @property
    def can_ask_system2(self) -> bool:
        """Whether there is a usable key for System 2."""
        return self._openrouter is not None

    def ask_system1(
        self,
        call: Call,
        *,
        state: str | Mapping[str, Any] | Sequence[Any],
        questions: Mapping[str, Choice | Noul],
    ) -> System1Answer:
        """Ask Jev the questions about `state`."""
        model = call.settings.system1.model
        request = system1_request(model, state, questions)

        def send() -> httpx2.Response:
            assert self._typesafe is not None  # noqa: S101 - `_check_key` ran first
            answered = self._typesafe.system_one(
                state,
                questions,
                model=model,
                timeout=call.settings.limits.call_timeout_seconds,
            )
            return answered.raw_http_response

        attempt_id, body, reused = self._attempt(
            call, request, send, lambda body: jev_answers(body, questions)
        )
        choices, yes_no = jev_answers(body, questions)
        return System1Answer(attempt_id, request.request_hash, reused, choices, yes_no)

    def ask_system2(
        self,
        call: Call,
        *,
        messages: Sequence[Mapping[str, Any]],
        output_schema: type[BaseModel],
        tools: Sequence[Mapping[str, Any]] = (),
        allow_tools: bool = True,
    ) -> System2Answer:
        """Ask the run's System 2 model for tool calls or an `output_schema`."""
        body = _system2_body(
            call.settings.system2, messages, output_schema, tools=tools, allow_tools=allow_tools
        )
        request = _system2_request(call.settings.system2, body)

        def send() -> httpx2.Response:
            assert self._openrouter is not None  # noqa: S101 - `_check_key` ran first
            return self._openrouter.post(
                "/chat/completions",
                cast_to=httpx2.Response,
                body=body,
                options={"timeout": call.settings.limits.call_timeout_seconds},
            )

        attempt_id, saved, reused = self._attempt(call, request, send, assistant_message)
        message, finish_reason = assistant_message(saved)
        if finish_reason == "length":
            raise InvalidOutput("cut_off", message, attempt_id)
        tool_calls = read_tool_calls(message)
        output: BaseModel | None = None
        text = message.get("content")
        if tool_calls:
            matches = bool(tools) and allow_tools
        elif isinstance(text, str):
            try:
                output = output_schema.model_validate_json(text)
            except ValidationError:
                matches = False
            else:
                matches = True
        else:
            matches = False
        if not matches:
            raise InvalidOutput("schema", message, attempt_id)
        return System2Answer(attempt_id, request.request_hash, reused, message, tool_calls, output)

    # One attempt

    def _attempt(
        self,
        call: Call,
        request: _Request,
        send: Callable[[], httpx2.Response],
        check: Callable[[dict[str, Any]], object],
    ) -> tuple[str, dict[str, Any], bool]:
        """The attempt's ID, its response body, and whether it was saved before.

        `check` raises `BadResponse` for a body that is not a usable response.
        """
        saved = self._completed(call, request.request_hash)
        if saved is not None:
            return saved[0], saved[1], True
        replay = call.settings.mode == "replay"
        recorded: dict[str, Any] = {}
        if replay:
            recorded = self._recording(request, call.repeat)
        else:
            self._check_pause(request.provider)
            self._check_key(request.provider)
        attempt_id = self._start(call, request)

        self._crash("mid_model_call", call)
        if replay and self._replay_delay_seconds > 0:
            self._sleep(self._replay_delay_seconds)
        usage = Usage()
        failure: tuple[str, int | None] | None = None
        refused = False
        body: dict[str, Any] = {}
        elapsed_ms: int | None = None  # of a live request
        outcome: Outcome = "no_answer"
        try:
            received = recorded
            if not replay:
                asked_at = self._monotonic()
                try:
                    response = send()
                finally:
                    elapsed_ms = round((self._monotonic() - asked_at) * 1000)
                outcome = "broken_answer"  # until it proves usable
                received = self._decoded(response)
            usage = read_usage(request.provider, request.price.input_nusd, received)
            # A provider could repeat a key; it must reach neither the row nor a recording.
            body = cast(dict[str, Any], self._redacted(received))
            check(body)
            outcome = "answered"
        except BadResponse as error:
            failure = str(error), error.status
        except (openai.APIStatusError, typesafe_sdk.TypeSafeAPIError) as error:
            status = error.status_code if isinstance(error, openai.APIStatusError) else error.status
            usage = read_usage(request.provider, request.price.input_nusd, error.body)
            refused = 400 <= status < 500 and status != 408
            outcome = "broken_answer" if 200 <= status < 300 else "http_error"
            failure = str(error) + providers_reason(error.body), status
        except Exception as error:
            failure = f"{type(error).__name__}: {error}", None
            if isinstance(error, _TIMEOUTS):
                outcome = "timeout"
        self._crash("after_response_before_save", call)

        # Raised outside the `except` blocks: the SDK's error holds the request and its key.
        if failure is not None:
            failed = self._fail(call, request.provider, attempt_id, usage, refused, failure)
            self._save_time(attempt_id, elapsed_ms, outcome)
            raise failed
        self._complete(attempt_id, usage, body)
        if not replay:
            with self._lock:
                self._failures.pop(request.provider, None)
                self._paused_until.pop(request.provider, None)
            self._save_time(attempt_id, elapsed_ms, outcome)
            if self._record:
                self._write_recording(request, call.repeat, body)
        return attempt_id, body, False

    def _decoded(self, response: httpx2.Response) -> dict[str, Any]:
        """The JSON object of a successful response."""
        try:
            body = json.loads(response.content)
        except (ValueError, RecursionError):
            raise BadResponse("the response is not JSON") from None
        if not isinstance(body, dict):
            raise BadResponse("the response is not a JSON object")
        return body

    def _redacted(self, value: object) -> object:
        """A copy of `value` without the keys."""
        if isinstance(value, str):
            for secret in self._secrets:
                value = value.replace(secret, "***")
            return value
        if isinstance(value, dict):
            return {self._redacted(name): self._redacted(item) for name, item in value.items()}
        if isinstance(value, list):
            return [self._redacted(item) for item in value]
        return value

    def _check_pause(self, provider: str) -> None:
        """Raise if the provider is paused."""
        with self._lock:
            left = self._paused_until.get(provider, 0) - self._clock()
        if left > 0:
            raise ProviderPaused(provider, left)

    def _check_key(self, provider: str) -> None:
        """Raise if there is no client for the provider."""
        client = self._typesafe if provider == TYPESAFE else self._openrouter
        if client is None:
            raise InvalidCall(f"no usable API key for {provider}")

    # Rows

    @staticmethod
    def _same_call(call: Call, request_hash: str) -> sa.ColumnElement[bool]:
        """Rows of this workflow, call key and request."""
        columns = store.attempts.c
        return sa.and_(
            columns.workflow_id == call.workflow_id,
            columns.purpose == call.purpose,
            columns.turn == call.turn,
            columns.revision == call.revision,
            columns.output_try == call.output_try,
            columns.request_hash == request_hash,
        )

    def _completed(self, call: Call, request_hash: str) -> tuple[str, dict[str, Any]] | None:
        """The ID and response of a completed attempt, if there is one."""
        columns = store.attempts.c
        query = (
            sa.select(columns.id, columns.response)
            .where(self._same_call(call, request_hash), columns.status == "completed")
            .order_by(columns.attempt_number.desc())
            .limit(1)
        )
        with store.read_session(self._engine) as session:
            row = session.execute(query).first()
        return None if row is None else (row.id, row.response)

    def _start(self, call: Call, request: _Request) -> str:
        """Check the limits and save the attempt as started, in one transaction."""
        columns = store.attempts.c
        live = call.settings.mode == "live"
        budget = self._budget() if live else 0  # read before the write lock is taken
        attempt_id = uuid.uuid4().hex
        with store.write_session(self._engine) as session:
            now = self._clock()
            if live:
                limits: list[tuple[LimitName, int, list[sa.ColumnElement[bool]]]] = [
                    ("budget", budget, [])
                ]
                if call.purpose == QUESTION:
                    about_cases = [columns.purpose == QUESTION]
                    limits.append(("questions", self._questions_nusd, about_cases))
                if call.run_id is not None and call.case_id is not None:
                    same_case = [columns.run_id == call.run_id, columns.case_id == call.case_id]
                    limits.append(("case", call.settings.system2.case_cost_nusd, same_case))
                if call.client_id is not None:
                    midnight = int(now // _DAY_SECONDS) * _DAY_SECONDS * 1000
                    today = [
                        columns.client_id == call.client_id,
                        columns.started_at >= midnight,
                        columns.started_at < midnight + _DAY_SECONDS * 1000,
                    ]
                    limits.append(("client_day", self._client_daily_nusd, today))
                counted = sa.func.coalesce(columns.cost_nusd, columns.reserve_nusd)
                total = sa.func.coalesce(sa.func.sum(counted), 0)
                for name, maximum, where in limits:
                    query = sa.select(total).where(columns.mode == "live", *where)
                    if session.execute(query).scalar_one() + request.reserve_nusd > maximum:
                        raise LimitExceeded(name)
            last = sa.select(sa.func.max(columns.attempt_number)).where(
                self._same_call(call, request.request_hash)
            )
            session.execute(
                sa.insert(store.attempts).values(
                    id=attempt_id,
                    workflow_id=call.workflow_id,
                    purpose=call.purpose,
                    turn=call.turn,
                    revision=call.revision,
                    output_try=call.output_try,
                    request_hash=request.request_hash,
                    attempt_number=(session.execute(last).scalar_one() or 0) + 1,
                    run_id=call.run_id,
                    case_id=call.case_id,
                    client_id=call.client_id,
                    process_id=os.getpid(),
                    mode=call.settings.mode,
                    status="started",
                    provider=request.provider,
                    model=request.model,
                    reserve_nusd=request.reserve_nusd,
                    started_at=int(now * 1000),
                )
            )
        return attempt_id

    def _finish(self, attempt_id: str, usage: Usage, values: dict[str, Any]) -> None:
        """Write the end of an attempt. An unknown cost stays NULL."""
        with store.write_session(self._engine) as session:
            session.execute(
                sa.update(store.attempts)
                .where(store.attempts.c.id == attempt_id)
                .values(
                    input_tokens=usage.input_tokens,
                    output_tokens=usage.output_tokens,
                    cost_nusd=usage.cost_nusd,
                    finished_at=int(self._clock() * 1000),
                    **values,
                )
            )

    def _complete(self, attempt_id: str, usage: Usage, body: dict[str, Any]) -> None:
        """Save a usable response."""
        model, provider = body.get("model"), body.get("provider")
        self._finish(
            attempt_id,
            usage,
            {
                "status": "completed",
                "served_model": model if isinstance(model, str) else None,
                "served_provider": provider if isinstance(provider, str) else None,
                "response": body,
            },
        )

    def _fail(
        self,
        call: Call,
        provider: str,
        attempt_id: str,
        usage: Usage,
        refused: bool,
        failure: tuple[str, int | None],
    ) -> ProviderError:
        """Save a failed attempt, count it towards the pause, and give the error to raise."""
        text, status = failure
        # Redacted before it is cut, so that no part of a key is left at the end.
        text = str(self._redacted(text))[:_ERROR_CHARS]
        if refused:
            usage = Usage(usage.input_tokens, usage.output_tokens, 0)
        self._finish(attempt_id, usage, {"status": "failed", "error": text})
        error = ProviderError(f"{provider} failed: {text}", provider, status)
        # A person's question must not stop the investigations.
        if error.retryable and call.settings.mode == "live" and call.purpose != QUESTION:
            limits = call.settings.limits
            with self._lock:
                self._failures[provider] = self._failures.get(provider, 0) + 1
                if self._failures[provider] >= limits.provider_failures:
                    self._paused_until[provider] = self._clock() + limits.provider_pause_seconds
        return error

    def _save_time(self, attempt_id: str, elapsed_ms: int | None, outcome: Outcome) -> None:
        """Save how long the request of an ended attempt took, or go on without it.

        A transaction of its own: a full disk undoes a whole one, and the answer is paid for.
        """
        if elapsed_ms is None:
            return
        with (
            suppress(Exception),
            store.write_session(self._engine, wait_ms=_TIME_WAIT_MS) as session,
        ):
            session.execute(
                sa.insert(store.call_times).values(
                    attempt_id=attempt_id, elapsed_ms=elapsed_ms, outcome=outcome
                )
            )

    # Recordings

    def _recording(self, request: _Request, repeat: int) -> dict[str, Any]:
        """The recorded response of a request, or `UnknownRequest`."""
        name = f"{request.request_hash}.{repeat}.json"
        if self._recordings is None or not (self._recordings / name).is_file():
            raise UnknownRequest(request.request_hash, repeat)
        try:
            saved = json.loads((self._recordings / name).read_text(encoding="utf-8"))
            if saved["provider"] != request.provider or not isinstance(saved["response"], dict):
                raise ValueError
        except (ValueError, KeyError, TypeError):
            raise InvalidCall(f"recording {name} is damaged") from None
        return cast(dict[str, Any], saved["response"])

    def _write_recording(self, request: _Request, repeat: int, body: dict[str, Any]) -> None:
        """Write a response for replay, replacing an earlier one in one step."""
        assert self._recordings is not None  # noqa: S101 - checked in `__init__`
        self._recordings.mkdir(parents=True, exist_ok=True)
        text = json.dumps({"provider": request.provider, "response": body}, ensure_ascii=False)
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=self._recordings, suffix=".tmp", delete=False
        ) as file:
            file.write(text)
        os.replace(file.name, self._recordings / f"{request.request_hash}.{repeat}.json")
