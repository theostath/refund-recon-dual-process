"""Both providers, as they answer the evaluation process, and the cases that they know.

The response shapes are those of `tests/t10_workflows/t10_fake.py`. The answer depends on the
request alone, except for the trouble that a process is given.
"""

import json
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import httpx2
from t15_cases import Item

from recon.domain import CorrectionType

JEV_COST = 42_000  # nano-dollars: 1,000 tokens
ASK_COST = 61_100  # `usage.cost` 6.11e-05
HOLD_SECONDS = 120


@dataclass(frozen=True)
class Script:
    """One case, and what the models say about it."""

    item: Item
    choice: CorrectionType  # System 1's
    sure: bool  # not sure: `low_confidence`, so System 2 is asked in the full flow
    offers: tuple[tuple[CorrectionType, float], ...] = ()  # System 2's, with Jev's support


def _script(
    name: str,
    choice: CorrectionType,
    sure: bool,
    *offers: tuple[CorrectionType, float],
    shape: str = "short",
    true: CorrectionType = "refund_too_low",
) -> Script:
    # Jev sees only the notes in the third baseline, so the name stands in the note as well.
    item = Item(name, shape, true, note=f"[{name}]")  # type: ignore[arg-type]
    return Script(item, choice, sure, offers)


LOW: tuple[CorrectionType, float] = ("refund_too_low", 0.9)
SCRIPTS = {
    script.item.name: script
    for script in (
        # Development
        _script("sure", "refund_too_low", True, LOW),
        _script("fix", "fee_retained_correctly", False, LOW),
        _script(
            "retreat",
            "refund_too_low",
            False,
            ("refund_too_low", 0.3),
            ("insufficient_evidence", 0.9),
        ),
        _script(
            "wait",
            "settlement_pending",
            True,
            ("settlement_pending", 0.9),
            shape="waiting",
            true="settlement_pending",
        ),
        # Test
        _script("easy", "refund_too_low", True, LOW),
        _script("killed", "fee_retained_correctly", False, LOW),
        _script("flaky", "fee_retained_correctly", False, LOW),
        _script("plain", "fee_retained_correctly", False, LOW),
    )
}
DEVELOPMENT = [SCRIPTS[name].item for name in ("sure", "fix", "retreat", "wait")]
TEST = [SCRIPTS[name].item for name in ("easy", "killed", "flaky", "plain")]
BASELINE_RIGHT = "sure"  # the one case that the third baseline gets right in development


class FakeProviders:
    """Answers for `SCRIPTS`, and logs every request."""

    def __init__(self, log: Callable[..., None], trouble: dict[str, str]) -> None:
        self.log = log
        self.trouble = dict(trouble)  # "case/purpose" to what its first request gets
        self.lock = threading.Lock()

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        """Give the trouble or the answer."""
        body = json.loads(request.read())
        if request.url.host == "openrouter.ai":
            data = json.loads(body["messages"][1]["content"])
            purpose, name = "system2", _name(data["records"])
        else:
            assert request.url.host == "api.typesafe.ai"
            purpose, name = _about_jev(body)
        with self.lock:
            trouble = self.trouble.pop(f"{name}/{purpose}", None)
        seen = {"body": body} if purpose == "baseline" else {}
        self.log(what="request", case=name, purpose=purpose, trouble=trouble, **seen)
        if trouble == "hold":
            time.sleep(HOLD_SECONDS)
        if trouble == "400":
            error = {"error": {"code": 400, "message": "no"}}
            return httpx2.Response(400, json=error, request=request)
        script = SCRIPTS[name]
        if purpose == "system2":
            return httpx2.Response(200, json=_system2(body, data, script), request=request)
        return httpx2.Response(200, json=_jev(body, script), request=request)


def _name(records: dict[str, Any]) -> str:
    return str(records["booking"]["id"]).removeprefix("booking-")


def _about_jev(body: dict[str, Any]) -> tuple[str, str]:
    """Which of Jev's requests this is, and its case."""
    questions = body["questions"]
    if "order_a" in questions:
        return "system1", _name(body["state"]["records"])
    if "supports_candidate" in questions:
        return "check", _name(body["state"]["records"])
    return "baseline", json.dumps(body["state"]).rsplit("[", 1)[1].split("]")[0]


def _choice(chosen: str, options: list[str], confidence: float) -> dict[str, Any]:
    others = max(len(options) - 1, 1)
    return {
        "type": "choice",
        "choice": chosen,
        "confidence": confidence,
        "probabilities": {o: 0.9 if o == chosen else 0.1 / others for o in options},
    }


def _jev(body: dict[str, Any], script: Script) -> dict[str, Any]:
    state, answers = body["state"], {}
    for name, question in body["questions"].items():
        if name in ("order_a", "order_b"):
            chosen = next(c["id"] for c in state["candidates"] if c["type"] == script.choice)
            confidence = 0.95 if script.sure else 0.2
            answers[name] = _choice(chosen, list(question["criteria"]), confidence)
        elif name == "type":
            kind = "insufficient_evidence"
            if script.item.name == BASELINE_RIGHT:
                kind = script.item.true
            answers[name] = _choice(kind, list(question["criteria"]), 0.5)
        elif name == "supports_candidate":
            types = {c["id"]: c["type"] for c in state["candidates"]}
            kind = types[state["proposed_candidate_id"]]
            answers[name] = {"type": "noul", "noul": dict(script.offers)[kind]}
        else:
            answers[name] = {"type": "noul", "noul": 0.97 if name == "enough_evidence" else 0.0}
    usage = {"input_tokens": 1_000, "output_tokens": 12}
    return {"model": body["model"], "answers": answers, "usage": usage}


def _system2(body: dict[str, Any], data: dict[str, Any], script: Script) -> dict[str, Any]:
    revision = sum(message["role"] == "assistant" for message in body["messages"])
    kind = script.offers[revision][0]
    proposal = {
        "candidate_id": next(c["id"] for c in data["candidates"] if c["type"] == kind),
        "claims": [{"kind": "record_exists", "record_id": f"payment-{script.item.name}"}],
        "explanation": "EXPLANATION-MARKER",
    }
    message = {"role": "assistant", "content": json.dumps(proposal), "refusal": None}
    return {
        "id": "gen-1",
        "object": "chat.completion",
        "created": 1795430642,
        "model": body["model"],
        "provider": "Anthropic",
        "choices": [{"index": 0, "finish_reason": "stop", "message": message}],
        "usage": {"prompt_tokens": 326, "completion_tokens": 57, "cost": 6.11e-05},
    }
