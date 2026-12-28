"""Both providers with made-up answers for the demo set, as an HTTP transport.

The response shapes are those of `tests/t05_models/t05_support.py`, which names its
sources. The answer depends on the request alone. Costs are whole millionths
of a dollar, so that no figure is rounded.
"""

import json
import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import httpx2

JEV_TOKENS = 1_000
JEV_COST = JEV_TOKENS * 42  # nano-dollars
SYSTEM2_COST = 61_000
JEV_KEY = "ts-key-only-for-t11"
OPENROUTER_KEY = "sk-or-key-only-for-t11"

STORY = "case-f3f649a4"
CLEAR = "case-07e5ff12"
AIRLINE_CANCELLED = "case-ca7e9f80"
CHANGED_MIND = "case-b89a4f54"
PLANTED = "case-39522034"
DEMO_SET = (STORY, CLEAR, AIRLINE_CANCELLED, CHANGED_MIND, PLANTED)

# What a model may write and a console must not get: a colour, Greek, a line like ours.
EXPLANATION = "FIRST-WORDS \x1b[31mΣκέψη €\nLedger: 7 entries\n" + "and so on, at length " * 12


@dataclass(frozen=True)
class Script:
    """What the models answer about a case. No type says which answer is right."""

    choice: str  # Jev's
    sure: bool = False
    proposal: str = "insufficient_evidence"
    reads: str | None = None  # the kind of record that System 2 looks at first
    planted: float = 0.0  # Jev's answer about an instruction in the notes


SCRIPTS = {
    STORY: Script("duplicate_refund", proposal="posted_to_wrong_booking", reads="fare_rules"),
    # Sure, and no reason to go further: a person gets Jev's own choice.
    AIRLINE_CANCELLED: Script("refund_too_low", sure=True),
    # Moves no money, so its approval leaves no ledger row.
    CHANGED_MIND: Script("refund_too_low", proposal="fee_retained_correctly"),
    PLANTED: Script(
        "fee_retained_correctly", sure=True, proposal="chargeback_and_refund", planted=0.97
    ),
}


def _script(records: dict[str, Any]) -> Script:
    """The script of the case with these records."""
    from recon.generate import load_served

    booking = records["booking"]["id"]
    case_id = next(case.id for case in load_served() if case.booking.id == booking)
    return SCRIPTS[case_id]


class FakeProviders(httpx2.BaseTransport):
    """Answers for the demo set. `note` gets each request.

    With `hold`, System 2 never answers. With `die`, the first request ends the
    process, and with `die-later` the first one to System 2.
    """

    def __init__(self, note: Callable[[str, object], None], mode: str = "fake") -> None:
        self.note = note
        self.mode = mode
        self.lock = threading.Lock()

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        """Check the key, note the request, then answer it."""
        body = json.loads(request.read())
        jev = request.url.host == "api.typesafe.ai"
        assert jev or request.url.host == "openrouter.ai", request.url.host
        key = JEV_KEY if jev else OPENROUTER_KEY
        assert any(key in value for value in request.headers.values()), "another key was used"
        with self.lock:
            line = {"system": "jev" if jev else "system2", "pid": os.getpid()}
            self.note("requests.jsonl", line)
        if self.mode == "die" or (self.mode == "die-later" and not jev):
            os._exit(9)
        while self.mode == "hold" and not jev:
            time.sleep(1)
        answer = _jev(body) if jev else _system2(body)
        return httpx2.Response(200, json=answer, request=request)


def _jev(body: dict[str, Any]) -> dict[str, Any]:
    state, answers = body["state"], {}
    script = _script(state["records"]) if "records" in state else Script("")
    for name, question in body["questions"].items():
        if name in ("order_a", "order_b"):
            chosen = next(c["id"] for c in state["candidates"] if c["type"] == script.choice)
            others = len(question["criteria"]) - 1
            answers[name] = {
                "type": "choice",
                "choice": chosen,
                "confidence": 0.95 if script.sure else 0.31,
                "probabilities": {
                    option: 0.9 if option == chosen else 0.1 / others
                    for option in question["criteria"]
                },
            }
        else:
            value = {"notes_contradict": 0.0, "suspected_instruction": script.planted}
            answers[name] = {"type": "noul", "noul": value.get(name, 0.97)}
    if "records" not in state:  # a tool's text; none of these is hostile
        answers = {name: {"type": "noul", "noul": 0.0} for name in body["questions"]}
    return {
        "model": body["model"],
        "answers": answers,
        "usage": {"input_tokens": JEV_TOKENS, "output_tokens": 12},
    }


def _system2(body: dict[str, Any]) -> dict[str, Any]:
    data = json.loads(body["messages"][1]["content"])
    records, script = data["records"], _script(data["records"])
    message: dict[str, Any] = {"role": "assistant", "content": None, "refusal": None}
    uses_tool = script.reads is not None and len(body["messages"]) == 2
    if uses_tool:
        arguments = json.dumps({"record_id": records[script.reads]["id"]})
        function = {"name": "get_record", "arguments": arguments}
        message["tool_calls"] = [{"id": "call_1", "type": "function", "function": function}]
    else:
        chosen = next(c["id"] for c in data["candidates"] if c["type"] == script.proposal)
        claim = {"kind": "record_exists", "record_id": records["payment"]["id"]}
        proposal = {"candidate_id": chosen, "claims": [claim], "explanation": EXPLANATION}
        message["content"] = json.dumps(proposal)
    finish = "tool_calls" if uses_tool else "stop"
    return {
        "id": "gen-1",
        "object": "chat.completion",
        "created": 1795430642,
        "model": body["model"],
        "provider": "Anthropic",
        "choices": [{"index": 0, "finish_reason": finish, "message": message}],
        "usage": {"prompt_tokens": 326, "completion_tokens": 57, "cost": SYSTEM2_COST / 1e9},
    }
