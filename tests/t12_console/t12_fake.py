"""Both providers, as an HTTP transport inside the worker process.

The real SDKs build and read every request. The answer depends on the request alone, so a
restarted worker gets the same one. The response shapes are those of the fake providers of T10.
"""

import json
import time
from pathlib import Path
from typing import Any

import httpx2
from t12_cases import EXPLANATION, Script, script

RELEASE = "release"
JEV_TOKENS = 1_000
JEV_COST = JEV_TOKENS * 42
SYSTEM2_COST = 61_100  # nano-dollars, as `usage.cost` 6.11e-05
HOLD_SECONDS = 120


class FakeProviders(httpx2.BaseTransport):
    """Answers as the case's script says."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        """Give the answer, after a wait if the script says so."""
        body = json.loads(request.read())
        jev = request.url.host == "api.typesafe.ai"
        assert jev or request.url.host == "openrouter.ai"
        records = (body["state"] if jev else json.loads(body["messages"][1]["content"]))["records"]
        name = str(records["booking"]["id"]).removeprefix("booking-")
        plan = script(name)
        if not jev and plan.hold:
            self._wait()
        answer = _jev(body, plan) if jev else _system2(body, name, plan)
        return httpx2.Response(200, json=answer, request=request)

    def _wait(self) -> None:
        deadline = time.monotonic() + HOLD_SECONDS
        while not (self.folder / RELEASE).exists():
            assert time.monotonic() < deadline, "nobody released the answer"
            time.sleep(0.02)


def _jev(body: dict[str, Any], plan: Script) -> dict[str, Any]:
    state, answers = body["state"], {}
    for name, question in body["questions"].items():
        if name in ("order_a", "order_b"):
            chosen = next(c["id"] for c in state["candidates"] if c["type"] == plan.choice)
            others = len(question["criteria"]) - 1
            answers[name] = {
                "type": "choice",
                "choice": chosen,
                "confidence": 0.95 if plan.sure else 0.25,
                "probabilities": {
                    option: 0.9 if option == chosen else 0.1 / others
                    for option in question["criteria"]
                },
            }
        else:
            values = {"supports_candidate": plan.support, "enough_evidence": 0.97}
            value = plan.claim if name.startswith("claim_") else values.get(name, 0.0)
            answers[name] = {"type": "noul", "noul": value}
    return {
        "model": body["model"],
        "answers": answers,
        "usage": {"input_tokens": JEV_TOKENS, "output_tokens": 12},
    }


def _system2(body: dict[str, Any], name: str, plan: Script) -> dict[str, Any]:
    candidates = json.loads(body["messages"][1]["content"])["candidates"]
    proposal = {
        "candidate_id": next(c["id"] for c in candidates if c["type"] == plan.choice),
        "claims": [
            {"kind": "record_exists", "record_id": f"payment-{name}"},
            {"kind": "note_meaning", "note_id": f"note-{name}", "statement": "It was cancelled."},
        ],
        "explanation": EXPLANATION,
    }
    message = {
        "role": "assistant",
        "content": json.dumps(proposal),
        "refusal": None,
        "reasoning": "RAW-REASONING",
        "reasoning_details": [
            {"type": "reasoning.text", "text": "RAW-REASONING", "signature": "s", "index": 0}
        ],
    }
    return {
        "id": "gen-1",
        "object": "chat.completion",
        "created": 1795430642,
        "model": body["model"],
        "provider": "Anthropic",
        "choices": [{"index": 0, "finish_reason": "stop", "message": message}],
        "usage": {"prompt_tokens": 326, "completion_tokens": 57, "cost": 6.11e-05},
    }
