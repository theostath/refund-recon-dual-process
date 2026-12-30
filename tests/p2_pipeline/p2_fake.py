"""Both providers and Langfuse, as an HTTP transport that keeps every request.

The response shapes are those of `tests/t05_models/t05_support.py`, which names its sources. The
models are echoes: whatever text a request holds stands in the answer again. So a name that gets
out once is also in the answers, the spans and the databases.
"""

import base64
import json
import os
import threading
import time
from pathlib import Path
from typing import Any

import httpx2

REQUESTS = "requests.jsonl"
LANGFUSE = "langfuse.jsonl"
HOLD_SECONDS = 120
READS = (  # what System 2 looks at in its first turns: all seven records
    ("get_record", ("booking", "payment")),
    ("get_record", ("fare", "refund")),
    ("get_record", ("settlement", "chargeback")),
    ("get_linked_booking", ("linked",)),
)
INVENTED = "PERSON_99"  # a placeholder that no case has


class FakeWorld(httpx2.BaseTransport):
    """Answers every case alike, but for words in its name.

    `hold1` and `hold2`: Jev's or System 2's first request waits for the file `release`.
    `doubted`: the check refuses every claim about a note, so a person sees failed claims.
    The baseline, which sees the notes alone, is right only in the second evaluation of a folder.
    """

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.lock = threading.Lock()

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        """Keep the request, then answer it."""
        content = request.read()
        host = request.url.host
        if host not in ("api.typesafe.ai", "openrouter.ai"):
            self.log(LANGFUSE, {"path": request.url.path, "body": base64.b64encode(content)})
            return httpx2.Response(200, json={}, request=request)
        body = json.loads(content)
        purpose, name = about(body)
        again = purpose == "baseline" and self.knows_the_baseline()
        self.log(REQUESTS, {"case": name, "purpose": purpose, "pid": os.getpid(), "body": body})
        turn = sum(message["role"] == "assistant" for message in body.get("messages", ()))
        if ("hold1" in name and purpose == "system1") or (
            "hold2" in name and purpose == "system2" and turn == 1
        ):
            self.wait()
        if purpose == "question":
            answer = echo(body)
        elif purpose == "system2":
            answer = _system2(body, name, turn)
        else:
            answer = _jev(body, purpose, name, again)
        return httpx2.Response(200, json=answer, request=request)

    def log(self, name: str, line: dict[str, Any]) -> None:
        """Append to a log. On Windows, threads that append at once lose lines."""
        with self.lock, (self.folder / name).open("a", encoding="utf-8") as file:
            file.write(json.dumps(line, default=bytes.decode) + "\n")

    def knows_the_baseline(self) -> bool:
        """Whether an earlier process has asked the baseline."""
        path = self.folder / REQUESTS
        lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
        asked = [one["pid"] for one in map(json.loads, lines) if one["purpose"] == "baseline"]
        return any(pid != os.getpid() for pid in asked)

    def wait(self) -> None:
        """Wait until the test lets go, or kills the process."""
        self.wait_for("release")

    def wait_for(self, name: str) -> None:
        """Wait until the test has made the file of this name, or kills the process."""
        deadline = time.monotonic() + HOLD_SECONDS
        while not (self.folder / name).exists():
            assert time.monotonic() < deadline, "nobody let go"
            time.sleep(0.02)


def about(body: dict[str, Any]) -> tuple[str, str]:
    """What a request is for, and its case; a tool's text and bare notes name no case."""
    if "messages" in body:
        data = json.loads(body["messages"][1]["content"])
        if "untrusted_question" in data:  # a question about a case, which its span does not name
            return "question", ""
        return "system2", _name(data["records"])
    state, questions = body["state"], body["questions"]
    if "order_a" in questions:
        return "system1", _name(state["records"])
    if "supports_candidate" in questions:
        return "check", _name(state["records"])
    return ("baseline" if "type" in questions else "screen"), ""


def echo(body: dict[str, Any]) -> dict[str, Any]:
    """The answer to a question about a case: the question again, which this kind may have."""
    question = json.loads(body["messages"][1]["content"])["untrusted_question"]
    text = json.dumps({"kind": "not_in_records", "text": question, "sources": []})
    return completion(body, {"role": "assistant", "content": text, "refusal": None}, "stop")


def completion(body: dict[str, Any], message: dict[str, Any], finish_reason: str) -> dict[str, Any]:
    """An answer of OpenRouter with this message."""
    return {
        "id": "gen-2",
        "object": "chat.completion",
        "created": 1795430642,
        "model": body["model"],
        "provider": "Anthropic",
        "choices": [{"index": 0, "finish_reason": finish_reason, "message": message}],
        "usage": {"prompt_tokens": 326, "completion_tokens": 57, "cost": 6.11e-05},
    }


def _name(records: dict[str, Any]) -> str:
    return str(records["booking"]["id"]).removeprefix("booking-")


def _chosen(candidates: list[dict[str, Any]]) -> str:
    """The first candidate with a refund that was too low, or else with any correction."""
    types = [c["type"] for c in candidates]
    kind = "refund_too_low" if "refund_too_low" in types else types[-1]
    return str(candidates[types.index(kind)]["id"])


def _jev(body: dict[str, Any], purpose: str, name: str, again: bool) -> dict[str, Any]:
    state, answers = body["state"], {}
    for question, asked in body["questions"].items():
        if question in ("order_a", "order_b", "type"):
            options = list(asked["criteria"])
            chosen = "chargeback_and_refund" if again else "insufficient_evidence"
            if purpose == "system1":
                chosen = _chosen(state["candidates"])
            answers[question] = {
                "type": "choice",
                "choice": chosen,
                "confidence": 0.2,  # so System 2 is always asked
                "probabilities": {
                    option: 0.9 if option == chosen else 0.1 / (len(options) - 1)
                    for option in options
                },
            }
        else:
            low = question in ("notes_contradict", "suspected_instruction") or purpose == "screen"
            refused = "doubted" in name and question.startswith("claim_")
            answers[question] = {"type": "noul", "noul": 0.03 if low or refused else 0.97}
    usage = {"input_tokens": 1_000, "output_tokens": 12}
    return {"model": body["model"], "answers": answers, "usage": usage}


def _system2(body: dict[str, Any], name: str, turn: int) -> dict[str, Any]:
    message: dict[str, Any] = {"role": "assistant", "content": None, "refusal": None}
    data = json.loads(body["messages"][1]["content"])
    payment = data["records"]["payment"]["id"]
    # The cases of the demo have other IDs; nothing is read there.
    reads = READS if payment == f"payment-{name}" else ()
    if turn < len(reads):
        tool, records = reads[turn]
        message["tool_calls"] = [
            {
                "id": f"call_{turn}_{record}",
                "type": "function",
                "function": {
                    "name": tool,
                    "arguments": json.dumps(
                        {"booking_id" if record == "linked" else "record_id": f"{record}-{name}"}
                    ),
                },
            }
            for record in records
        ]
    else:
        message["content"] = json.dumps(_proposal(data))
    message["reasoning"] = str(body["messages"][-1]["content"])
    return {
        "id": "gen-1",
        "object": "chat.completion",
        "created": 1795430642,
        "model": body["model"],
        "provider": "Anthropic",
        "choices": [
            {
                "index": 0,
                "finish_reason": "tool_calls" if message.get("tool_calls") else "stop",
                "message": message,
            }
        ],
        "usage": {"prompt_tokens": 326, "completion_tokens": 57, "cost": 6.11e-05},
    }


def _proposal(data: dict[str, Any]) -> dict[str, Any]:
    """The explanation and the claims repeat the notes as they were sent."""
    notes = data["untrusted_notes"]
    claims = [
        {"kind": "note_meaning", "note_id": note["id"], "statement": note["text"]} for note in notes
    ]
    return {
        "candidate_id": _chosen(data["candidates"]),
        "claims": [
            {"kind": "record_exists", "record_id": data["records"]["payment"]["id"]},
            *claims,
        ],
        "explanation": " | ".join(note["text"] for note in notes) + f" | {INVENTED}",
    }
