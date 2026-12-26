"""Both providers, as an HTTP transport inside the worker process.

The real SDKs build and read every request. The response shapes are those of
`tests/t05_models/t05_support.py`, which names its sources. The answer depends on the request alone,
so a restarted worker gets the same one.
"""

import json
import os
import threading
import time
from collections import Counter
from pathlib import Path
from typing import Any

import httpx2
from t10_cases import EXPLANATION, HOSTILE, SCRIPTS, Propose, Purpose, Script, Trouble, Use

JEV_TOKENS = 1_000
JEV_COST = JEV_TOKENS * 42
SYSTEM2_COST = 61_100  # nano-dollars, as `usage.cost` 6.11e-05
SLOW_SECONDS = 1.3  # over the time limit of one second that test_limits sets
REQUEST_LOG = "requests.jsonl"
HOLD_SECONDS = 120


class FakeProviders(httpx2.BaseTransport):
    """Answers for `SCRIPTS`, and writes a line to the log for every request it receives."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.lock = threading.Lock()
        self.received: Counter[tuple[str, str]] = Counter()

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        """Log the request, then give its trouble or its answer."""
        body = json.loads(request.read())
        jev = request.url.host == "api.typesafe.ai"
        assert jev or request.url.host == "openrouter.ai"
        purpose, name = _about_jev(body) if jev else ("system2", _name(_data(body)["records"]))
        script = SCRIPTS[name]
        trouble = self._log(purpose, name, script)
        if trouble in ("hold", "hold-503"):
            self._wait_for(self.folder / f"release-{name}")
        if trouble == "slow":
            time.sleep(SLOW_SECONDS)
        elif trouble == "offline":
            raise httpx2.ConnectError("refused", request=request)
        elif trouble in ("503", "400", "hold-503"):
            status = int(trouble.removeprefix("hold-"))
            error = {"error": {"code": status, "message": "no"}}
            return httpx2.Response(status, json=error, request=request)
        answer = _jev(body, purpose, script) if jev else _system2(body, name, script)
        return httpx2.Response(200, json=answer, request=request)

    def _log(self, purpose: Purpose, name: str, script: Script) -> Trouble | None:
        line = json.dumps({"case": name, "purpose": purpose, "pid": os.getpid()})
        with self.lock:
            with (self.folder / REQUEST_LOG).open("a", encoding="utf-8") as log:
                log.write(line + "\n")
            number = self.received[purpose, name]
            self.received[purpose, name] += 1
        planned = script.trouble.get(purpose, ())
        return planned[number] if number < len(planned) else None

    def _wait_for(self, path: Path) -> None:
        deadline = time.monotonic() + HOLD_SECONDS
        while not path.exists():
            assert time.monotonic() < deadline, f"nobody made {path.name}"
            time.sleep(0.02)


def _name(records: dict[str, Any]) -> str:
    return str(records["booking"]["id"]).removeprefix("booking-")


def _data(body: dict[str, Any]) -> dict[str, Any]:
    """The first user message of a conversation with System 2."""
    return json.loads(body["messages"][1]["content"])


def _about_jev(body: dict[str, Any]) -> tuple[Purpose, str]:
    """Which of the three Jev requests this is, and its case."""
    state, questions = body["state"], body["questions"]
    if "order_a" in questions:
        return "system1", _name(state["records"])
    if "supports_candidate" in questions:
        return "check", _name(state["records"])
    return "screen", state["untrusted_text"].rsplit("[", 1)[1].removesuffix("]")


def _jev(body: dict[str, Any], purpose: Purpose, script: Script) -> dict[str, Any]:
    state, answers = body["state"], {}
    for name, question in body["questions"].items():
        if name in ("order_a", "order_b"):
            chosen = next(c["id"] for c in state["candidates"] if c["type"] == script.choice)
            others = len(question["criteria"]) - 1
            answers[name] = {
                "type": "choice",
                "choice": chosen,
                "confidence": 0.95 if script.sure else 0.2,
                "probabilities": {
                    option: 0.9 if option == chosen else 0.1 / others
                    for option in question["criteria"]
                },
            }
        else:
            value = 0.0 if name in ("notes_contradict", "suspected_instruction") else 0.97
            if purpose == "screen" and HOSTILE in state["untrusted_text"]:
                value = 0.99
            answers[name] = {"type": "noul", "noul": value}
    return {
        "model": body["model"],
        "answers": answers,
        "usage": {"input_tokens": JEV_TOKENS, "output_tokens": 12},
    }


def _system2(body: dict[str, Any], name: str, script: Script) -> dict[str, Any]:
    number = sum(message["role"] == "assistant" for message in body["messages"])
    turn = script.turns[number]
    message: dict[str, Any] = {
        "role": "assistant",
        "content": None,
        "refusal": None,
        "reasoning": f"Σκέψη {number}",
        "reasoning_details": [
            {"type": "reasoning.text", "text": f"Σκέψη {number}", "signature": "s", "index": 0}
        ],
    }
    if isinstance(turn, Use):
        message["tool_calls"] = [
            {
                "id": f"call_{number}_{index}",
                "type": "function",
                "function": {
                    "name": tool,
                    "arguments": json.dumps({"record_id": f"{record}-{name}"}),
                },
            }
            for index, (tool, record) in enumerate(turn.calls)
        ]
    else:
        message["content"] = json.dumps(_proposal(body, name, turn))
    return {
        "id": "gen-1",
        "object": "chat.completion",
        "created": 1795430642,
        "model": body["model"],
        "provider": "Anthropic",
        "choices": [
            {
                "index": 0,
                "finish_reason": "tool_calls" if isinstance(turn, Use) else "stop",
                "message": message,
            }
        ],
        "usage": {"prompt_tokens": 326, "completion_tokens": 57, "cost": 6.11e-05},
    }


def _proposal(body: dict[str, Any], name: str, turn: Propose) -> dict[str, Any]:
    chosen = next(c["id"] for c in _data(body)["candidates"] if c["type"] == turn.type)
    record = f"payment-{name}" if turn.true else "payment-of-nobody"
    return {
        "candidate_id": chosen,
        "claims": [{"kind": "record_exists", "record_id": record}],
        "explanation": EXPLANATION,
    }
