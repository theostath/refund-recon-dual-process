"""A data folder of P2 with questions: who asks, what the fake answers, and what was saved."""

import json
import time
from collections.abc import Sequence
from http.cookies import SimpleCookie
from pathlib import Path
from typing import Any
from unittest import mock

import httpx2
import p2_support
import sqlalchemy as sa
from p2_cases import make_case
from p2_support import COOKIE, ORIGIN, PASSWORD, Worker, wait_until
from q1_fake import REPLIES, TOGETHER

from recon import store
from recon.config import Settings
from recon.models import choose_system2
from recon.service import Service

WORKER = Path(__file__).with_name("q1_worker.py")
MINUTE = 60_000
DOLLAR = 1_000_000_000
# Noon of a day in UTC, so that no test is near midnight.
NOON = 1_798_286_400_000

GOOD = {"kind": "answer", "text": "The case waits for a person.", "sources": ["status"]}


class World(p2_support.World):
    """One data folder. The test process is the console; workers are other processes."""

    def __init__(self, folder: Path, cases: Sequence[str], **settings: Any) -> None:  # noqa: ANN401
        """Make the accounts, and use these settings instead of P2's."""
        super().__init__(folder, cases)
        self.changes |= settings
        self.settings = Settings(**self.changes)
        self.service.close()
        self.service = Service(self.settings, cases=[make_case(name) for name in cases])

    def start_worker(self, detector: str = "scripted", **settings: Any) -> Worker:  # noqa: ANN401
        """Start a worker with the providers of this folder, and settings of its own."""
        with (
            mock.patch.object(p2_support, "WORKER", WORKER),
            mock.patch.object(self, "changes", self.changes | settings),
        ):
            return super().start_worker(detector)

    # Cases

    def closed_run(self, *names: str, **snapshot: Any) -> str:  # noqa: ANN401 - fields of it
        """A run whose cases were cancelled before anyone looked at them; gives its ID.

        No worker touches it, and its cases can still be asked about.
        """
        run_id = f"run-{'-'.join(names)}-{time.monotonic_ns()}"
        chosen = self.settings.snapshot().model_copy(update=snapshot)
        with store.write_session(self.engine) as session:
            store.create_run(
                session,
                run_id=run_id,
                kind="full",
                started_by=self.people["operator"],
                snapshot=choose_system2(chosen, chosen.system2.model),
                case_ids=[f"case-{name}" for name in names],
                on_unavailable="refuse",
            )
            for name in names:
                store.cancel_case(
                    session, run_id=run_id, case_id=f"case-{name}", actor=self.people["operator"]
                )
        return run_id

    def add_attempt(self, workflow_id: str, **changes: Any) -> None:  # noqa: ANN401 - columns
        """Save an attempt of a model call; without changes one of a question that cost nothing."""
        with store.write_session(self.engine) as session:
            session.execute(
                sa.insert(store.attempts).values(
                    **{
                        "id": f"attempt-{time.monotonic_ns()}-{workflow_id}",
                        "workflow_id": workflow_id,
                        "purpose": "question",
                        "turn": 0,
                        "revision": 0,
                        "output_try": 0,
                        "request_hash": "0" * 64,
                        "attempt_number": 1,
                        "process_id": 1,
                        "mode": "live",
                        "status": "failed",
                        "provider": "openrouter",
                        "model": "anthropic/claude-haiku-5.5",
                        "reserve_nusd": 0,
                        "cost_nusd": 0,
                        "started_at": NOON,
                    }
                    | changes
                )
            )

    # Questions

    def ask(self, run_id: str, name: str, question: str, person: str = "approver") -> str:
        """This person asks about a case in the console's service; gives the question's ID."""
        return self.service.ask_question(
            actor=self.people[person], run_id=run_id, case_id=f"case-{name}", question=question
        )

    def replies(self, *planned: dict[str, Any]) -> None:
        """What the provider says to the next requests about questions."""
        path = self.folder / REPLIES
        script = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        first = len(self.about_questions())
        script |= {str(number): reply for number, reply in enumerate(planned, first)}
        path.write_text(json.dumps(script), encoding="utf-8")

    def about_questions(self) -> list[dict[str, Any]]:
        """The bodies of the requests about questions, in order."""
        return [one["body"] for one in self.requests(purpose="question")]

    def most_together(self) -> int:
        """The most requests about questions that were under way at once."""
        return max(one["together"] for one in self._lines(TOGETHER))

    def question(self, question_id: str) -> dict[str, Any]:
        """The row of a question."""
        (row,) = self.rows("questions", id=question_id)
        return row

    def ended(self, question_id: str) -> dict[str, Any]:
        """Wait until a question has its answer or its problem; gives its row."""

        def ends() -> bool:
            """Whether it is no longer waiting."""
            for worker in self.workers[-1:]:
                assert worker.process.poll() is None, f"the worker ended: {worker.text()[-3000:]}"
            return bool(self.question(question_id)["state"] != "queued")

        wait_until(ends, f"the end of a question\n{self.printed()}")
        return self.question(question_id)

    def change(self, question_id: str, **values: Any) -> None:  # noqa: ANN401 - columns
        """Change a row of a question."""
        with store.write_session(self.engine) as session:
            session.execute(
                sa.update(store.questions).where(store.questions.c.id == question_id).values(values)
            )

    def add_questions(self, number: int, **changes: Any) -> list[str]:  # noqa: ANN401 - columns
        """Save answered questions of the approver directly; gives their IDs."""
        found = [f"{len(self.rows('questions')) + n:032x}" for n in range(number)]
        with store.write_session(self.engine) as session:
            for question_id in found:
                session.execute(
                    sa.insert(store.questions).values(
                        **{
                            "id": question_id,
                            "run_id": "run-other",
                            "case_id": "case-other",
                            "asked_by": self.people["approver"],
                            "asked_at": NOON,
                            "question": "Why?",
                            "state": "answered",
                            "kind": "answer",
                            "answer": "Because.",
                            "sources": ["status"],
                            "names": {},
                        }
                        | changes
                    )
                )
        return found

    def sign_in(self, person: str) -> "Person":
        """This person with a session in the console."""
        answer = self.client.post(
            "/api/sign-in",
            json={"username": person, "password": PASSWORD},
            headers={"Origin": ORIGIN},
        )
        assert answer.status_code == 200, answer.text
        cookie = SimpleCookie(answer.headers["set-cookie"])[COOKIE].value
        self.client.cookies.clear()
        return Person(self, cookie)


class Person:
    """Somebody who is signed in to the console."""

    def __init__(self, world: World, cookie: str) -> None:
        """Keep the session."""
        self.world = world
        self.headers = {"Cookie": f"{COOKIE}={cookie}", "Origin": ORIGIN}

    def get(self, path: str) -> httpx2.Response:
        """Read something."""
        return self.world.client.get(path, headers=self.headers)

    def post(self, path: str, body: object) -> httpx2.Response:
        """Send something as JSON."""
        return self.world.client.post(path, json=body, headers=self.headers)


def questions_path(run_id: str, name: str = "one") -> str:
    """The address of the questions about a case."""
    return f"/api/runs/{run_id}/cases/case-{name}/questions"


def data_of(body: dict[str, Any]) -> dict[str, Any]:
    """What a request about a question shows the model."""
    data: dict[str, Any] = json.loads(body["messages"][1]["content"])
    return data
