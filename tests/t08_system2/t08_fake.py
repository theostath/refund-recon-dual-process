"""A stand-in for `ModelAccess` that records requests and plays a script.

The shapes of assistant messages follow `tests/t05_models/t05_support.py`, which names its sources:
https://openrouter.ai/docs/guides/features/tool-calling.md and
https://openrouter.ai/docs/guides/best-practices/reasoning-tokens.md.
"""

import copy
import itertools
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ValidationError
from typesafe_sdk import Choice, Noul

from recon.domain import Proposal
from recon.models import Call, InvalidOutput, ToolCall

type Message = dict[str, Any]


@dataclass(frozen=True)
class CutOff:
    """An answer that ran into `max_tokens`."""

    message: Message


type Scripted = Message | CutOff | Exception


@dataclass(frozen=True)
class Answer:
    """The fields of T5's two answers that a caller may use."""

    message: Message = field(default_factory=dict)
    tool_calls: tuple[ToolCall, ...] = ()
    output: BaseModel | None = None
    choices: Mapping[str, Any] = field(default_factory=dict)
    yes_no: Mapping[str, float] = field(default_factory=dict)
    attempt_id: str = "attempt-marker"
    request_hash: str = "0" * 64
    reused: bool = False


@dataclass(frozen=True)
class Asked:
    """One recorded System 2 request. `body` is JSON, so later changes cannot reach it."""

    call: Call
    body: str
    output_schema: type[BaseModel]
    allow_tools: bool

    @property
    def messages(self) -> list[Message]:
        """The messages as the provider would read them."""
        return json.loads(self.body)["messages"]

    @property
    def tools(self) -> list[Message]:
        """The tools as the provider would read them."""
        return json.loads(self.body)["tools"]

    @property
    def case_data(self) -> dict[str, Any]:
        """The first user message."""
        return json.loads(self.messages[1]["content"])

    @property
    def tool_contents(self) -> list[dict[str, Any]]:
        """The content of every tool message, in order."""
        return [json.loads(m["content"]) for m in self.messages if m["role"] == "tool"]


@dataclass(frozen=True)
class Judged:
    """One recorded System 1 request."""

    call: Call
    body: str

    @property
    def state(self) -> dict[str, Any]:
        """The state as the provider would read it."""
        return json.loads(self.body)["state"]

    @property
    def questions(self) -> dict[str, Any]:
        """The questions as the provider would read them."""
        return json.loads(self.body)["questions"]


@dataclass
class FakeModels:
    """Plays `script` to System 2. Jev finds nothing suspicious and agrees unless told otherwise."""

    script: list[Scripted] = field(default_factory=list)
    screen: Callable[[str], float] = lambda _text: 0.0
    checks: list[Mapping[str, float] | Exception] = field(default_factory=list)
    asked: list[Asked] = field(default_factory=list)
    screened: list[Judged] = field(default_factory=list)
    checked: list[Judged] = field(default_factory=list)

    @property
    def count(self) -> int:
        """How many model calls were made."""
        return len(self.asked) + len(self.screened) + len(self.checked)

    def ask_system2(
        self,
        call: Call,
        *,
        messages: Sequence[Mapping[str, Any]],
        output_schema: type[BaseModel],
        tools: Sequence[Mapping[str, Any]] = (),
        allow_tools: bool = True,
    ) -> Answer:
        """Record the request, then answer as T5 does."""
        body = json.dumps(
            {"messages": list(messages), "tools": list(tools)}, ensure_ascii=False, allow_nan=False
        )
        body.encode()  # a lone surrogate could not be sent
        self.asked.append(Asked(call, body, output_schema, allow_tools))
        assert_well_formed(self.asked[-1].messages)
        assert self.script, "System 2 was asked more often than the script allows"
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        if isinstance(item, CutOff):
            raise InvalidOutput("cut_off", item.message, "attempt-marker")
        message = copy.deepcopy(item)
        calls = tuple(
            ToolCall(c["id"], c["function"]["name"], c["function"]["arguments"])
            for c in message.get("tool_calls") or []
        )
        if calls and allow_tools and tools:
            return Answer(message=message, tool_calls=calls)
        try:
            if calls:
                raise ValueError("a tool call where none is allowed")
            output = output_schema.model_validate_json(message["content"])
        except (ValidationError, ValueError):
            raise InvalidOutput("schema", message, "attempt-marker") from None
        return Answer(message=message, output=output)

    def ask_system1(
        self,
        call: Call,
        *,
        state: str | Mapping[str, Any] | Sequence[Any],
        questions: Mapping[str, Choice | Noul],
    ) -> Answer:
        """Record the request, then answer a screen or a check."""
        dumped = {name: q.model_dump(mode="json") for name, q in questions.items()}
        body = json.dumps({"state": state, "questions": dumped}, ensure_ascii=False)
        body.encode()
        request = Judged(call, body)
        assert all(isinstance(q, Noul) for q in questions.values())
        if call.purpose == "screen":
            self.screened.append(request)
            value = self.screen(request.state["untrusted_text"])
            return Answer(yes_no={"suspected_instruction": value})
        assert call.purpose == "check", f"unexpected System 1 call: {call.purpose}"
        self.checked.append(request)
        values = self.checks.pop(0) if self.checks else {}
        if isinstance(values, Exception):
            raise values
        assert values.keys() <= questions.keys(), "the test answers a question nobody asked"
        return Answer(yes_no={name: values.get(name, 1.0) for name in questions})


def assert_well_formed(messages: list[Message]) -> None:
    """What providers demand: every tool call is answered at once, in order, and only once."""
    assert [m["role"] for m in messages[:2]] == ["system", "user"]
    waiting: list[str] = []
    for message in messages[1:]:
        if message["role"] == "tool":
            assert message.keys() == {"role", "tool_call_id", "content"}
            assert waiting, "a tool message without a call"
            assert message["tool_call_id"] == waiting.pop(0)
        else:
            assert not waiting, "a tool call without an answer"
            assert message["role"] in ("user", "assistant")
            waiting = [c["id"] for c in message.get("tool_calls") or []]
    assert not waiting
    assert messages[-1]["role"] != "assistant", "nothing new to answer"


# Scripted answers

_numbers = itertools.count(1)


def _reasoning(number: int) -> Message:
    """Reasoning blocks of both kinds, with content that no code would make up."""
    return {
        "refusal": None,
        "reasoning": f"Σκέψη {number}",
        "reasoning_details": [
            {
                "type": "reasoning.text",
                "text": f"Σκέψη {number}",
                "signature": f"sha256:{number:08x}",
                "id": None,
                "index": 0,
            },
            {
                "type": "reasoning.encrypted",
                "data": f"eyJ{number}",
                "id": f"r-{number}",
                "index": 1,
            },
        ],
    }


def use(*calls: tuple[str, object]) -> Message:
    """An answer that calls tools. Arguments that are not text are written as JSON."""
    number = next(_numbers)
    return {
        "role": "assistant",
        "content": None,
        **_reasoning(number),
        "tool_calls": [
            {
                "id": f"call_{number}_{index}",
                "type": "function",
                "function": {
                    "name": name,
                    "arguments": args if isinstance(args, str) else json.dumps(args),
                },
            }
            for index, (name, args) in enumerate(calls)
        ],
    }


def record(record_id: object) -> tuple[str, object]:
    """A call of `get_record`."""
    return "get_record", {"record_id": record_id}


def linked(booking_id: object) -> tuple[str, object]:
    """A call of `get_linked_booking`."""
    return "get_linked_booking", {"booking_id": booking_id}


def say(content: str) -> Message:
    """An answer in text."""
    return {"role": "assistant", "content": content, **_reasoning(next(_numbers))}


def propose(proposal: Proposal) -> Message:
    """A final answer."""
    return say(proposal.model_dump_json())
