"""The providers of P2, which also answer questions as a test tells them to.

The file `replies.json` in the data folder has the replies, one for each request about a question in
their order, also across processes. After the last one, or without the file, the fake echoes the
question as P2's does, so a name that gets out is also in the answer. A reply is
`{"kind", "text", "sources"}`, or has one of these keys:

- `status`: an HTTP error with this status.
- `raw`: this content, whatever it is.
- `cut_off`: the content ends in the middle, for its length.
- `hold`: wait for the file of this name before answering with the rest of the reply.
"""

import json
from pathlib import Path
from typing import Any

import httpx2
import p2_fake
from p2_fake import REQUESTS

REPLIES = "replies.json"
DOWN = "system2_down"  # a file that makes every request of System 2 fail
TOGETHER = "together.jsonl"  # how many requests about questions were under way, at each request


class QuestionWorld(p2_fake.FakeWorld):
    """P2's providers with scripted answers to questions."""

    def __init__(self, folder: Path) -> None:
        """Start with no request under way."""
        super().__init__(folder)
        self.under_way = 0

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        """Answer a request about a question by the script, and any other as P2 does."""
        body = question_body(request)
        if body is None:
            if request.url.host == "openrouter.ai" and (self.folder / DOWN).exists():
                self.log(REQUESTS, {"case": "", "purpose": "system2", "pid": 0, "body": {}})
                return httpx2.Response(503, json={"error": {"code": 503}}, request=request)
            return super().handle_request(request)
        with self.lock:
            number = self.asked()
            self.under_way += 1
            together = self.under_way
        self.log(TOGETHER, {"together": together})
        self.log(REQUESTS, {"case": "", "purpose": "question", "pid": 0, "body": body})
        try:
            return self.reply(request, body, number)
        finally:
            with self.lock:
                self.under_way -= 1

    def asked(self) -> int:
        """How many requests about questions this folder has had."""
        path = self.folder / TOGETHER
        return len(path.read_text(encoding="utf-8").splitlines()) if path.exists() else 0

    def reply(self, request: httpx2.Request, body: dict[str, Any], number: int) -> httpx2.Response:
        """The scripted reply with this number, or an echo."""
        path = self.folder / REPLIES
        script = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        planned = script.get(str(number))
        if planned is None:
            return httpx2.Response(200, json=p2_fake.echo(body), request=request)
        if "hold" in planned:
            self.wait_for(planned.pop("hold"))
        if "status" in planned:
            failure = {"error": {"code": planned["status"], "message": "down"}}
            return httpx2.Response(planned["status"], json=failure, request=request)
        cut_off = planned.pop("cut_off", False)
        content = planned["raw"] if "raw" in planned else json.dumps(planned)
        answer = p2_fake.completion(
            body,
            {"role": "assistant", "content": content, "refusal": None},
            "length" if cut_off else "stop",
        )
        return httpx2.Response(200, json=answer, request=request)


def question_body(request: httpx2.Request) -> dict[str, Any] | None:
    """The body of a request about a question; `None` for any other request."""
    if request.url.host != "openrouter.ai":
        return None
    body: dict[str, Any] = json.loads(request.read())
    return body if p2_fake.about(body)[0] == "question" else None
