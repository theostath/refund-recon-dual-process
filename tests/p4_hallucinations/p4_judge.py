"""The judge as a fake provider, an evaluation that is large enough for the audit, and its file."""

import io
import json
import re
import sys
import threading
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from typing import Any

import httpx2
import pytest
import sqlalchemy as sa
from p4_support import Seen, item, said, start, write
from t15_world import Done, World

from recon import store

OPTIONS = ("supported", "not_supported", "no_statement")
SUPPORTED = (0.9, 0.06, 0.04)
UNSUPPORTED = (0.05, 0.9, 0.05)
NO_STATEMENT = (0.1, 0.1, 0.8)
LIVE = ("--live", "--max-usd", "1")

type Rule = Callable[[str], tuple[float, float, float]]


class Refused(Exception):
    """Jev answers this request with an error that nobody repeats."""


class Jev:
    """Judges each sentence by a rule, and keeps every request."""

    def __init__(self) -> None:
        self.rule: Rule = lambda _sentence: SUPPORTED
        self.bodies: list[dict[str, Any]] = []
        self.lock = threading.Lock()

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        """Answer one request. Nothing but the judge may ask anything here."""
        assert request.url.host == "api.typesafe.ai", request.url
        body = json.loads(request.read())
        with self.lock:
            self.bodies.append(body)
        sentences = body["state"]["sentences"]
        assert sentences.keys() == body["questions"].keys()
        answers = {}
        try:
            for name in body["questions"]:
                values = dict(zip(OPTIONS, self.rule(sentences[name]), strict=True))
                answers[name] = {
                    "type": "choice",
                    "choice": max(values, key=lambda option: values[option]),
                    "confidence": 0.8,
                    "probabilities": values,
                }
        except Refused:
            error = {"error": {"code": 400, "message": "no"}}
            return httpx2.Response(400, json=error, request=request)
        usage = {"input_tokens": 1_000, "output_tokens": 12}
        answer = {"model": body["model"], "answers": answers, "usage": usage}
        return httpx2.Response(200, json=answer, request=request)

    def asked(self) -> list[list[str]]:
        """The sentences of each request."""
        return [list(body["state"]["sentences"].values()) for body in self.bodies]


def judge_calls(world: World) -> list[dict[str, Any]]:
    """The saved calls of the judge, in the order they were made."""
    return [row for row in world.rows(store.attempts) if row["purpose"] == "judge"]


# Enough for the audit

SENTENCES = (
    "The airline cancelled, so the whole payment was due back.",
    "The payment was €345.70.",
    "PERSON_2 says that form K is hers.",
    "The second refund was paid on 6 May 2026.",
    "No other candidate fits as well.",
)
ITEMS = tuple(item(f"many-{n}") for n in range(40))


def write_many(world: World) -> None:
    """Forty case-runs with five sentences each, and the first three cases a second time."""
    with world.writing() as session:
        rows = start(world, session=session)
        seen = [Seen(one, (said(" ".join(SENTENCES), about=one),)) for one in ITEMS]
        write(rows, "both", 0, seen)
        write(rows, "both", 1, seen[:3])


# The audit's file


def audit_file(world: World) -> dict[str, Any]:
    """The one file of the audit."""
    (path,) = world.database.parent.glob("audit-*.json")
    found: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    assert path.name == f"audit-{found['manifest_hash']}.json"
    return found


def change_audit(world: World, change: Callable[[dict[str, Any]], None]) -> None:
    """Change the file in place."""
    (path,) = world.database.parent.glob("audit-*.json")
    found = json.loads(path.read_text(encoding="utf-8"))
    change(found)
    path.write_bytes(json.dumps(found, ensure_ascii=False).encode())


def label_all(found: dict[str, Any]) -> None:
    """A person who finds every planted mistake, and no other."""
    for sentence in found["sentences"]:
        sentence["label"] = "not_supported" if sentence["planted"] else "supported"


def answer_as(world: World, flagged: Callable[[dict[str, Any]], bool]) -> None:
    """Change Jev's saved answers about the sentences of the audit."""
    columns = store.attempts.c
    with world.writing() as session:
        for one in audit_file(world)["sentences"]:
            where = [
                columns.purpose == "judge",
                columns.workflow_id.endswith(f":{one['run_id']}:{one['case_id']}"),
                columns.turn == (1 if one["planted"] else 0),
            ]
            response = session.scalars(sa.select(columns.response).where(*where)).one()
            values = UNSUPPORTED if flagged(one) else SUPPORTED
            answer = response["answers"][f"sentence_{one['number']}"]
            answer["probabilities"] = dict(zip(OPTIONS, values, strict=True))
            answer["choice"] = OPTIONS[values.index(max(values))]
            session.execute(sa.update(store.attempts).where(*where).values(response=response))


# A person at the terminal


class Person(io.StringIO):
    """Types these answers, and looks at the world before each."""

    def __init__(self, answers: Sequence[str], look: Callable[[], None] = lambda: None) -> None:
        super().__init__()
        self.answers: Iterator[str] = iter(answers)
        self.look = look

    def readline(self, _size: int = -1, /) -> str:
        """The next line, or the end of the input."""
        self.look()
        answer = next(self.answers, None)
        if answer == "CTRL-C":
            raise KeyboardInterrupt
        return "" if answer is None else f"{answer}\n"


@contextmanager
def typing(person: Person) -> Iterator[None]:
    """Let this person sit at the terminal."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(sys, "stdin", person)
        yield


def label(
    world: World, *answers: str, look: Callable[[], None] = lambda: None, **environment: str
) -> Done:
    """Run `recon eval label` with these answers."""
    with typing(Person(answers, look)):
        return world.eval("label", **environment)


def shown_sentences(output: str) -> list[int]:
    """The numbers of the sentences that were shown."""
    return [int(number) for number in re.findall(r"Sentence (\d+) of \d+", output)]
