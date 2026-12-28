"""Private helpers of `recon.models`: the SDK edges, the time limit and response parsing."""

import re
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, cast

import httpx2
import openai
from pydantic import BaseModel, SecretStr, ValidationError
from typesafe_sdk import Choice, ChoiceAnswer, Noul, NoulAnswer

TYPESAFE = "typesafe"
OPENROUTER = "openrouter"
MAX_COST_NUSD = 10**18  # anything above is not a cost, and would not fit the column


# The time limit of a call


class CallTooSlow(Exception):
    """The whole call took too long. Not an HTTP library error, so no SDK wraps it."""


class _TimedStream(httpx2.SyncByteStream):
    """A response body that is given up once the call's time has passed."""

    def __init__(self, stream: httpx2.SyncByteStream, check: Callable[[], None]) -> None:
        """Wrap the provider's stream."""
        self._stream = stream
        self._check = check

    def __iter__(self) -> Iterator[bytes]:
        """Pass the chunks on while there is time."""
        for chunk in self._stream:
            self._check()
            yield chunk
        self._check()

    def close(self) -> None:
        """Close the provider's stream."""
        self._stream.close()


class TimedTransport(httpx2.BaseTransport):
    """Limits each request, from sending it to the last byte, to its own timeout."""

    def __init__(self, inner: httpx2.BaseTransport, monotonic: Callable[[], float]) -> None:
        """Wrap the transport that does the sending."""
        self._inner = inner
        self._monotonic = monotonic

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        """Send, checking the time when the headers and each chunk arrive."""
        limit = request.extensions["timeout"]["read"]
        started = self._monotonic()

        def check() -> None:
            if self._monotonic() - started >= limit:
                raise CallTooSlow(f"the call took {limit} seconds or more")

        response = self._inner.handle_request(request)
        try:
            check()
        except CallTooSlow:
            response.close()
            raise
        return httpx2.Response(
            response.status_code,
            headers=response.headers,
            stream=_TimedStream(cast(httpx2.SyncByteStream, response.stream), check),
            extensions=response.extensions,
        )

    def close(self) -> None:
        """Close the inner transport."""
        self._inner.close()


# What a provider sent back


@dataclass(frozen=True)
class ToolCall:
    """A tool the model wants run; `arguments` is the unparsed JSON string."""

    id: str
    name: str
    arguments: str


@dataclass(frozen=True)
class Usage:
    """Tokens and cost as far as a response tells them; `None` is unknown."""

    input_tokens: int | None = None
    output_tokens: int | None = None
    cost_nusd: int | None = None


class BadResponse(Exception):
    """A response that is an error, or not of the documented shape."""

    def __init__(self, text: str, status: int | None = 200) -> None:
        """Keep the text and the status."""
        super().__init__(text)
        self.status = status


def _count(value: object) -> int | None:
    """A token count, or `None` if it is not one."""
    if isinstance(value, int) and not isinstance(value, bool) and 0 <= value < MAX_COST_NUSD:
        return value
    return None


def _dollars_to_nusd(value: object) -> int | None:
    """A cost in dollars as whole nano-dollars, or `None` if it is not one."""
    if not isinstance(value, int | float) or isinstance(value, bool):
        return None
    # The shortest text of a float is what the provider wrote; binary arithmetic could lose one.
    nusd = Decimal(str(value)) * 1_000_000_000
    if not nusd.is_finite() or not 0 <= nusd < MAX_COST_NUSD:
        return None
    return int(nusd.to_integral_value(ROUND_HALF_UP))


def read_usage(provider: str, input_nusd: int, body: object) -> Usage:
    """Read the tokens and the cost of a response body."""
    usage = body.get("usage") if isinstance(body, dict) else None
    if not isinstance(usage, dict):
        return Usage()
    if provider == TYPESAFE:
        tokens = _count(usage.get("input_tokens"))
        cost = None if tokens is None else tokens * input_nusd
        return Usage(tokens, _count(usage.get("output_tokens")), cost)
    return Usage(
        _count(usage.get("prompt_tokens")),
        _count(usage.get("completion_tokens")),
        _dollars_to_nusd(usage.get("cost")),
    )


def jev_answers(
    body: dict[str, Any], questions: Mapping[str, Choice | Noul]
) -> tuple[dict[str, ChoiceAnswer], dict[str, float]]:
    """The answer to every question, or `BadResponse`."""
    answers = body.get("answers")
    if not isinstance(answers, dict):
        raise BadResponse("the response has no answers")
    choices: dict[str, ChoiceAnswer] = {}
    yes_no: dict[str, float] = {}
    for name, question in questions.items():
        try:
            if isinstance(question, Choice):
                choices[name] = ChoiceAnswer.model_validate(answers.get(name))
            else:
                yes_no[name] = NoulAnswer.model_validate(answers.get(name)).noul
        except ValidationError:
            raise BadResponse(f"the response has no valid answer to {name!r}") from None
    return choices, yes_no


def _raise_inner_error(error: object) -> None:
    """Raise for the `error` object that OpenRouter can put inside a 200."""
    if not error:
        return
    code = error.get("code") if isinstance(error, dict) else None
    text = error.get("message") if isinstance(error, dict) else error
    status = int(str(code)) if str(code).isdecimal() else 200
    raise BadResponse(f"the response holds an error: {code} {text}", status)


def assistant_message(body: dict[str, Any]) -> tuple[dict[str, Any], str | None]:
    """The message and finish reason of a chat response, or `BadResponse`."""
    _raise_inner_error(body.get("error"))
    choices = body.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise BadResponse("the response has no choices")
    choice = choices[0]
    _raise_inner_error(choice.get("error"))
    finish_reason = choice.get("finish_reason")
    if finish_reason == "error":
        raise BadResponse("the response ended with an error")
    message = choice.get("message")
    if not isinstance(message, dict) or message.get("role") != "assistant":
        raise BadResponse("the response has no assistant message")
    if finish_reason != "length":  # a cut-off answer is paid for, whatever is in it
        read_tool_calls(message)
    return message, finish_reason


def read_tool_calls(message: dict[str, Any]) -> tuple[ToolCall, ...]:
    """The tool calls of a message, or `BadResponse`."""
    found = message.get("tool_calls") or []
    if not isinstance(found, list):
        raise BadResponse("the response's tool calls are not a list")
    calls = []
    for item in found:
        function = item.get("function") if isinstance(item, dict) else None
        if not isinstance(function, dict):
            raise BadResponse("the response holds a malformed tool call")
        values = (item.get("id"), function.get("name"), function.get("arguments"))
        if not all(isinstance(value, str) for value in values):
            raise BadResponse("the response holds a malformed tool call")
        calls.append(ToolCall(*cast(tuple[str, str, str], values)))
    return tuple(calls)


# Requests and keys


def strict_schema(output_schema: type[BaseModel]) -> dict[str, Any]:
    """A `response_format` in which every property is required and no others are allowed."""
    name = re.sub(r"[^A-Za-z0-9_-]", "_", output_schema.__name__)[:64]
    function = openai.pydantic_function_tool(output_schema, name=name)["function"]
    schema = _without_discriminators(function.get("parameters"))
    return {
        "type": "json_schema",
        "json_schema": {"name": name, "strict": True, "schema": schema},
    }


def _without_discriminators(schema: object) -> object:
    """Plain `anyOf` in place of pydantic's tagged unions, which Anthropic refuses.

    Nothing is lost: each kind of claim still fixes its own `kind`.
    """
    if isinstance(schema, list):
        return [_without_discriminators(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    tagged = isinstance(schema.get("oneOf") or schema.get("anyOf"), list)
    return {
        ("anyOf" if tagged and name == "oneOf" else name): _without_discriminators(item)
        for name, item in schema.items()
        if not (tagged and name == "discriminator")
    }


def providers_reason(body: object) -> str:
    """What the provider behind OpenRouter said, or nothing."""
    inner = body.get("error", body) if isinstance(body, dict) else None
    metadata = inner.get("metadata") if isinstance(inner, dict) else None
    raw = metadata.get("raw") if isinstance(metadata, dict) else None
    return f": {raw}" if isinstance(raw, str) else ""


def as_json_value(value: object) -> object:
    """Turn other mappings and sequences into ones that can be written, as the SDK does."""
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, Sequence) and not isinstance(value, str | bytes | bytearray):
        return list(value)
    raise TypeError(f"{type(value).__name__} is not JSON")


def stripped_key(secret: SecretStr | None) -> str | None:
    """The stripped key, or `None` if there is none."""
    value = secret.get_secret_value().strip() if secret else ""
    return value or None


def usable_key(key: str) -> bool:
    """Whether a key can go into a header; others would surface in encoding errors."""
    return key.isascii() and key.isprintable() and " " not in key
