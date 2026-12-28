"""A stand-in for `ModelAccess` that records requests and gives prepared answers.

Answers use the SDK's own `ChoiceAnswer`. Its shape is described in
https://docs.typesafe.ai/primitives/choice.md and https://docs.typesafe.ai/primitives/noul.md.
"""

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from typesafe_sdk import Choice, ChoiceAnswer, Noul

from recon.config import Settings
from recon.models import Call


@dataclass(frozen=True)
class Answer:
    """The fields of `System1Answer` that T5 promises."""

    choices: Mapping[str, ChoiceAnswer]
    yes_no: Mapping[str, float]
    attempt_id: str = "attempt-1"
    request_hash: str = "0" * 64
    reused: bool = False


@dataclass(frozen=True)
class Request:
    """One recorded request. `body` is JSON, so later changes to the arguments cannot reach it."""

    call: Call
    questions: Mapping[str, Choice | Noul]
    body: str

    @property
    def state(self) -> dict[str, Any]:
        """The state as the provider would read it."""
        return json.loads(self.body)["state"]

    def question(self, name: str) -> dict[str, Any]:
        """One question as the provider would read it."""
        return json.loads(self.body)["questions"][name]


@dataclass
class FakeModels:
    """Gives `probabilities` and `confidence` by question name; an even spread if not told."""

    probabilities: Mapping[str, Mapping[str, float]] = field(default_factory=dict)
    confidence: Mapping[str, float] = field(default_factory=dict)
    yes_no: Mapping[str, float] = field(default_factory=dict)
    error: Exception | None = None
    requests: list[Request] = field(default_factory=list)

    def ask_system1(
        self,
        call: Call,
        *,
        state: str | Mapping[str, Any] | Sequence[Any],
        questions: Mapping[str, Choice | Noul],
    ) -> Answer:
        """Record the request, then answer or fail."""
        dumped = {name: q.model_dump(mode="json") for name, q in questions.items()}
        body = json.dumps(
            {"state": state, "questions": dumped}, ensure_ascii=False, allow_nan=False
        )
        self.requests.append(Request(call, dict(questions), body))
        if self.error is not None:
            raise self.error
        choices = {n: self._choose(n, q) for n, q in questions.items() if isinstance(q, Choice)}
        nouls = {n: self.yes_no.get(n, 0.5) for n, q in questions.items() if isinstance(q, Noul)}
        return Answer(choices, nouls)

    def _choose(self, name: str, question: Choice) -> ChoiceAnswer:
        """The prepared answer to one choice."""
        options = list(question.criteria)
        spread = dict(self.probabilities.get(name, {o: 1 / len(options) for o in options}))
        return ChoiceAnswer(
            choice=max(spread, key=lambda option: spread[option]),
            confidence=self.confidence.get(name, 0.0),
            probabilities=spread,
        )

    @property
    def only_request(self) -> Request:
        """The request, if there was exactly one."""
        (request,) = self.requests
        return request


def make_call(**changes: int | str) -> Call:
    """A call as T10 would build it."""
    fields: dict[str, Any] = {
        "workflow_id": "case:run-marker:case-marker",
        "purpose": "from-the-caller",
        "settings": Settings().snapshot(),
        "repeat": 2,
        "run_id": "run-marker",
        "case_id": "case-marker",
        "client_id": "client-marker",
    }
    return Call(**(fields | changes))
