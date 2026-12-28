"""Fake providers and builders for the T5 tests.

Fakes replace the HTTP transport, below the real SDKs. Sources of the response shapes:

- Jev: the examples in https://docs.typesafe.ai/api/system-one.md and
  https://docs.typesafe.ai/primitives/choice.md, and `SystemOneResponse` in typesafe-sdk 0.7.6.
- OpenRouter: the Chat Completions example and types in
  https://openrouter.ai/docs/api/reference/overview.md, `ChatResult` in
  https://openrouter.ai/openapi.json, and the `reasoning_details` types in
  https://openrouter.ai/docs/guides/best-practices/reasoning-tokens.md.
- Errors: https://openrouter.ai/docs/api/reference/errors-and-debugging.md, and the 400 and 422
  schemas in the TypeSafe page above.
"""

import json
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import httpx2
import pytest
import sqlalchemy as sa
from pydantic import BaseModel, ConfigDict, SecretStr
from typesafe_sdk import Choice, Noul

from recon import models, store
from recon.config import RunSnapshot, Settings

JEV = "jev-1.16.0"
HAIKU = "anthropic/claude-haiku-5.5"
MAX_TOKENS = 2_000
DOLLAR = 1_000_000_000
START = 1_780_315_200.0  # 2026-06-01 12:00 UTC

TYPESAFE_KEY = "ts-key-7f3a91"
OPENROUTER_KEY = "sk-or-v1-5c20de"

SYSTEM1_COST = 120 * 42
SYSTEM2_COST = 61_100  # 326 tokens in and 57 out; int(6.11e-05 * 1e9) would give 61_099

System = Literal["typesafe", "openrouter"]
SYSTEMS: tuple[System, ...] = ("typesafe", "openrouter")
type Reply = httpx2.Response | Exception | Callable[[httpx2.Request], httpx2.Response]


class Verdict(BaseModel):
    """A small output schema."""

    model_config = ConfigDict(extra="forbid")

    candidate_id: str
    explanation: str


VERDICT = Verdict(candidate_id="c-low", explanation="Ελλιπής επιστροφή.")

QUESTIONS: dict[str, Choice | Noul] = {
    "order_a": Choice(
        instructions="Which correction fits?",
        criteria={"c-low": "The refund is too low", "c-fee": "The fee was kept correctly"},
    ),
    "enough_evidence": Noul(instructions="Is the evidence enough?"),
}
STATE = {"notes": ["The airline cancelled the flight."]}

TOOL: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "get_booking",
        "description": "Read a booking",
        "parameters": {
            "type": "object",
            "properties": {"booking_id": {"type": "string"}},
            "required": ["booking_id"],
        },
    },
}
MESSAGES: tuple[dict[str, Any], ...] = (
    {"role": "system", "content": "Choose a candidate."},
    {"role": "user", "content": "Refund €40 short."},
)

# The first of them as Claude gets it.
MARKED = {
    "role": "system",
    "content": [
        {"type": "text", "text": MESSAGES[0]["content"], "cache_control": {"type": "ephemeral"}}
    ],
}


@dataclass
class Clock:
    """A clock that moves only when told to."""

    now: float = START

    def __call__(self) -> float:
        return self.now


@dataclass
class SlowBody(httpx2.SyncByteStream):
    """A response body whose chunks each take some time. An endless one must not be read out."""

    chunks: list[bytes]
    seconds: float  # for each chunk
    timer: Clock
    endless: bool = False
    closed: bool = False

    def __iter__(self) -> Iterator[bytes]:
        for chunk in self.chunks:
            self.timer.now += self.seconds
            yield chunk
        if self.endless:
            pytest.fail("the call went on reading a response that never ends")

    def close(self) -> None:
        self.closed = True


@dataclass
class FakeProvider:
    """Answers requests in order, and keeps them. Asking for more than it has fails the test."""

    replies: list[Reply] = field(default_factory=list)
    requests: list[httpx2.Request] = field(default_factory=list)

    @property
    def transport(self) -> httpx2.MockTransport:
        """The transport to give to `ModelAccess`."""
        return httpx2.MockTransport(self.handle)

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        """Give the next reply."""
        self.requests.append(request)
        if not self.replies:
            pytest.fail(f"unexpected request number {len(self.requests)} to {request.url}")
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply if isinstance(reply, httpx2.Response) else reply(request)

    def body(self, index: int = -1) -> dict[str, Any]:
        """The JSON body of one request."""
        request = self.requests[index]
        assert "content-encoding" not in request.headers, "the zstd extra is not installed"
        return json.loads(request.content)


def compact(body: object) -> bytes:
    """JSON as both SDKs send it."""
    return json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()


def reserve_for(system: System, body: object) -> int:
    """A token for each byte, 500 more, and `max_tokens`, at list price."""
    if system == "typesafe":
        return (len(compact(body)) + 500) * 42
    return (len(compact(body)) + 500) * 100 + MAX_TOKENS * 500


# Response bodies


def jev_body(
    answers: Mapping[str, Any] | None = None, input_tokens: int | None = 120
) -> dict[str, Any]:
    """A System One response to `QUESTIONS`."""
    return {
        "model": JEV,
        "answers": answers
        if answers is not None
        else {
            "order_a": {
                "type": "choice",
                "choice": "c-low",
                "confidence": 0.7,
                "probabilities": {"c-low": 0.85, "c-fee": 0.15},
            },
            "enough_evidence": {"type": "noul", "noul": 0.98},
        },
        "usage": {"input_tokens": input_tokens, "output_tokens": 12},
    }


def answer_message(content: str | None = None) -> dict[str, Any]:
    """An assistant message that gives a final answer."""
    return {
        "role": "assistant",
        "content": VERDICT.model_dump_json() if content is None else content,
        "refusal": None,
        "reasoning": "The refund is short.",
        "reasoning_details": [
            {
                "type": "reasoning.text",
                "text": "The refund is short.",
                "signature": "sha256:abc123def456",
                "id": "reasoning-text-1",
                "index": 0,
            }
        ],
    }


def tool_message() -> dict[str, Any]:
    """An assistant message that thinks, then calls a tool."""
    return {
        "role": "assistant",
        "content": None,
        "refusal": None,
        "reasoning": "Χρειάζεται έλεγχος κράτησης.",
        "reasoning_details": [
            {
                "type": "reasoning.text",
                "text": "Χρειάζεται έλεγχος κράτησης.",
                "signature": "sha256:abc123def456",
                "id": None,
                "index": 0,
            },
            {
                "type": "reasoning.encrypted",
                "data": "eyJlbmNyeXB0ZWQiOiJ0cnVlIn0=",
                "id": "reasoning-encrypted-1",
                "index": 1,
            },
        ],
        "tool_calls": [
            {
                "id": "call_abc123",
                "type": "function",
                "function": {"name": "get_booking", "arguments": '{"booking_id": "b-2"}'},
            }
        ],
    }


def chat_body(
    message: Mapping[str, Any] | None = None,
    *,
    finish_reason: str = "stop",
    prompt_tokens: int = 326,
    completion_tokens: int = 57,
    cost: float | None = 6.11e-05,
) -> dict[str, Any]:
    """An OpenRouter Chat Completions response."""
    return {
        "id": "gen-1795430642-6gWd5yqNOcR4rpmZj49T",
        "object": "chat.completion",
        "created": 1795430642,
        "model": HAIKU,
        "provider": "Anthropic",
        "system_fingerprint": None,
        "choices": [
            {
                "index": 0,
                "logprobs": None,
                "finish_reason": finish_reason,
                "native_finish_reason": "end_turn",
                "message": dict(message) if message is not None else answer_message(),
            }
        ],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
            "prompt_tokens_details": {"cached_tokens": 0},
            "completion_tokens_details": {"reasoning_tokens": 0},
            "cost": cost,
            "is_byok": False,
        },
    }


def good_body(system: System) -> dict[str, Any]:
    """The usual good response of a provider."""
    return jev_body() if system == "typesafe" else chat_body()


def ok(body: object) -> httpx2.Response:
    """A 200 with headers that must never be saved."""
    return httpx2.Response(200, json=body, headers={"set-cookie": "session=cookie-e81b"})


def good(system: System) -> httpx2.Response:
    """The usual good response, as HTTP."""
    return ok(good_body(system))


def refusal(system: System, status: int, text: str = "Something went wrong") -> httpx2.Response:
    """An HTTP error in the provider's own shape."""
    if system == "openrouter":
        return httpx2.Response(status, json={"error": {"code": status, "message": text}})
    if status == 422:
        detail: object = [{"loc": ["body", "state"], "msg": text, "type": "missing"}]
    else:
        detail = text
    return httpx2.Response(status, json={"detail": detail})


# Calls


def snapshot(
    mode: str = "live",
    system2: Mapping[str, Any] | None = None,
    limits: Mapping[str, Any] | None = None,
) -> RunSnapshot:
    """A run's settings, with the values the tests rely on."""
    values = {"effort": "low", "max_tokens": MAX_TOKENS, "provider": "anthropic"}
    return Settings(
        model_mode=mode, system2=values | dict(system2 or {}), limits=dict(limits or {})
    ).snapshot()


def make_call(**changes: Any) -> models.Call:  # noqa: ANN401 - any field
    """A call of the first case."""
    values: dict[str, Any] = {
        "workflow_id": "case:run-1:case-1",
        "purpose": "first",
        "run_id": "run-1",
        "case_id": "case-1",
    }
    if "settings" not in changes:
        values["settings"] = snapshot()
    return models.Call(**(values | changes))


def make_access(
    engine: sa.Engine,
    provider: FakeProvider | None = None,
    **changes: Any,  # noqa: ANN401 - any argument
) -> models.ModelAccess:
    """Model access with fake keys, a fake provider and a large budget."""
    values: dict[str, Any] = {
        "budget": lambda: 5 * DOLLAR,
        "typesafe_api_key": SecretStr(TYPESAFE_KEY),
        "openrouter_api_key": SecretStr(OPENROUTER_KEY),
        "transport": (provider or FakeProvider()).transport,
        "clock": Clock(),
        "monotonic": Clock(0),
    }
    return models.ModelAccess(engine, **(values | changes))


def ask1(
    access: models.ModelAccess,
    call: models.Call | None = None,
    **changes: Any,  # noqa: ANN401 - any argument of the method
) -> models.System1Answer:
    """The usual System 1 request."""
    values: dict[str, Any] = {"state": STATE, "questions": QUESTIONS}
    return access.ask_system1(call or make_call(), **(values | changes))


def ask2(
    access: models.ModelAccess,
    call: models.Call | None = None,
    **changes: Any,  # noqa: ANN401 - any argument of the method
) -> models.System2Answer:
    """The usual System 2 request."""
    values: dict[str, Any] = {"messages": MESSAGES, "output_schema": Verdict}
    return access.ask_system2(call or make_call(), **(values | changes))


def ask(
    system: System, access: models.ModelAccess, call: models.Call | None = None
) -> models.System1Answer | models.System2Answer:
    """The usual request to either system."""
    return ask1(access, call) if system == "typesafe" else ask2(access, call)


# Rows


def attempts(engine: sa.Engine) -> list[dict[str, Any]]:
    """All attempts, oldest first."""
    table = store.metadata.tables["attempts"]
    with engine.connect() as connection:
        found = connection.execute(sa.select(table).order_by(sa.text("rowid")))
        return [dict(row) for row in found.mappings()]


def add_attempt(engine: sa.Engine, **changes: Any) -> None:  # noqa: ANN401 - any column
    """Save an earlier attempt of another workflow directly."""
    count = len(attempts(engine))
    row: dict[str, Any] = {
        "id": f"earlier-{count}",
        "workflow_id": f"earlier-{count}",
        "purpose": "first",
        "turn": 0,
        "revision": 0,
        "output_try": 0,
        "request_hash": "0" * 64,
        "attempt_number": 1,
        "process_id": 1,
        "mode": "live",
        "status": "completed",
        "provider": "openrouter",
        "model": HAIKU,
        "reserve_nusd": 0,
        "started_at": int(START * 1000),
    }
    with store.write_session(engine) as session:
        session.execute(sa.insert(store.metadata.tables["attempts"]).values(**(row | changes)))


def write_recording(
    folder: Path, request_hash: str, repeat: int, provider: System, response: object
) -> None:
    """Write a recording by hand, as T8 and T11 do."""
    folder.mkdir(exist_ok=True)
    text = json.dumps({"provider": provider, "response": response}, ensure_ascii=False)
    (folder / f"{request_hash}.{repeat}.json").write_text(text, encoding="utf-8")
