"""Q6: asking and reading over HTTP, as `tests/t12_console/INTERFACE.md` describes it."""

from typing import Any

import httpx2
import pytest
import sqlalchemy as sa
from p2_support import ORIGIN
from q1_support import MINUTE, Person, World, questions_path

from recon import permissions, store

TEXT = "Why did this case come to me, and is Zebedee right?"
FIELDS = {
    "id",
    "asked_at",
    "question",
    "state",
    "kind",
    "answer",
    "sources",
    "problem",
    "case_read_at",
    "answered_at",
}


@pytest.fixture
def run_id(world: World) -> str:
    """A run of the cases `one` and `two`."""
    return world.closed_run("one", "two")


@pytest.fixture
def approver(world: World) -> Person:
    """An approver who is signed in."""
    return world.sign_in("approver")


def refused(answer: httpx2.Response) -> tuple[int, str]:
    """Status and code of a refusal, whose message is a sentence."""
    error = answer.json()["error"]
    assert set(error) == {"code", "message"}
    assert error["message"].strip()
    return answer.status_code, error["code"]


def finish(world: World, question_id: str) -> None:
    """End a question with an answer that has a name in it."""
    world.change(question_id, names={"PERSON_1": "Zebedee"}, case_read_at=5, workflow_queued_at=4)
    with store.write_session(world.engine) as session:
        assert store.save_answer(
            session,
            question_id=question_id,
            kind="answer",
            answer="PERSON_1 is right.",
            sources=["note-1-one", "status"],
            limits=world.settings.questions,
        )


# Asking and reading


def test_a_question_is_taken_and_read_while_it_waits(
    world: World, run_id: str, approver: Person
) -> None:
    empty = approver.get(questions_path(run_id))
    assert (empty.status_code, empty.json()) == (
        200,
        {"off_reason": None, "left_case": 10, "left_today": 40, "questions": []},
    )

    taken = approver.post(questions_path(run_id), {"question": TEXT})

    assert taken.status_code == 200
    (row,) = world.rows("questions")
    assert taken.json() == {"id": row["id"]}
    assert (row["asked_by"], row["question"]) == (world.people["approver"], TEXT)
    found = approver.get(questions_path(run_id)).json()
    assert (found["off_reason"], found["left_case"], found["left_today"]) == (None, 9, 39)
    assert found["questions"] == [
        {
            "id": row["id"],
            "asked_at": row["asked_at"],
            "question": TEXT,
            "state": "queued",
            "kind": None,
            "answer": None,
            "sources": [],
            "problem": None,
            "case_read_at": None,
            "answered_at": None,
        }
    ]


def test_an_answer_is_read_with_the_names(world: World, run_id: str, approver: Person) -> None:
    question_id = approver.post(questions_path(run_id), {"question": TEXT}).json()["id"]
    finish(world, question_id)

    (found,) = approver.get(questions_path(run_id)).json()["questions"]

    assert set(found) == FIELDS
    assert (found["state"], found["kind"]) == ("answered", "answer")
    assert found["answer"] == "Zebedee is right."
    assert found["sources"] == ["note-1-one", "status"]
    assert found["case_read_at"] == 5
    assert found["answered_at"] == world.question(question_id)["answered_at"]


def test_a_problem_is_read_as_its_code(world: World, run_id: str, approver: Person) -> None:
    question_id = approver.post(questions_path(run_id), {"question": TEXT}).json()["id"]
    with store.write_session(world.engine) as session:
        store.save_failure(session, question_id=question_id, problem="no_key")

    (found,) = approver.get(questions_path(run_id)).json()["questions"]

    assert (found["state"], found["problem"], found["answer"]) == ("failed", "no_key", None)


def test_a_question_that_nobody_took_reads_as_failed_and_the_next_can_be_asked(
    world: World, run_id: str, approver: Person
) -> None:
    """AC-11, also without a worker."""
    first = approver.post(questions_path(run_id), {"question": TEXT}).json()["id"]
    world.change(first, asked_at=world.question(first)["asked_at"] - 10 * MINUTE)

    (found,) = approver.get(questions_path(run_id)).json()["questions"]
    assert (found["state"], found["problem"]) == ("failed", "expired")

    assert approver.post(questions_path(run_id), {"question": "Again?"}).status_code == 200
    states = [one["state"] for one in approver.get(questions_path(run_id)).json()["questions"]]
    assert states == ["failed", "queued"]


def test_nobody_else_reads_a_question(world: World, run_id: str, approver: Person) -> None:
    """AC-4, an admin and the audit log included."""
    finish(world, approver.post(questions_path(run_id), {"question": TEXT}).json()["id"])

    for name in ("viewer", "operator", "senior", "admin"):
        other = world.sign_in(name)
        answer = other.get(questions_path(run_id))
        assert answer.status_code == 200
        assert answer.json()["questions"] == [], name
        assert answer.json()["left_case"] == 10
        for path in (f"/api/runs/{run_id}/cases/case-one", "/api/cases", "/api/summary"):
            assert "Zebedee" not in other.get(path).text
    audit = world.sign_in("admin").get("/api/audit")
    assert "question.ask" in audit.text
    assert "Zebedee" not in audit.text


# Refusals


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"question": None},
        {"question": 7},
        {"question": ""},
        {"question": "  \n "},
        {"question": "x" * 501},
        {"question": TEXT, "case": "case-two"},
        [TEXT],
    ],
    ids=["missing", "null", "number", "empty", "blank", "long", "more", "list"],
)
def test_a_body_that_is_not_a_question(
    world: World,
    run_id: str,
    approver: Person,
    body: Any,  # noqa: ANN401 - anything
) -> None:
    answer = approver.post(questions_path(run_id), body)

    assert refused(answer) == (422, "invalid")
    assert "Zebedee" not in answer.text
    assert "xxx" not in answer.text
    assert world.rows("questions") == []


def test_a_second_open_question_is_a_conflict(world: World, run_id: str, approver: Person) -> None:
    approver.post(questions_path(run_id), {"question": TEXT})

    answer = approver.post(questions_path(run_id, "two"), {"question": TEXT})

    assert refused(answer) == (409, "question_open")
    assert len(world.rows("questions")) == 1


@pytest.mark.parametrize(
    ("there", "about_case"), [(10, True), (40, False)], ids=["for the case", "for the day"]
)
def test_the_limits_are_429(
    world: World, run_id: str, approver: Person, there: int, about_case: bool
) -> None:
    where = {"run_id": run_id, "case_id": "case-one"} if about_case else {}
    # Those of a day are of now, not of the fixed noon.
    question_id = approver.post(questions_path(run_id, "two"), {"question": TEXT}).json()["id"]
    now = world.question(question_id)["asked_at"]
    finish(world, question_id)
    world.add_questions(there - (not about_case), asked_at=now, **where)
    found = approver.get(questions_path(run_id)).json()
    assert found["left_case" if about_case else "left_today"] == 0

    answer = approver.post(questions_path(run_id), {"question": TEXT})

    assert refused(answer) == (429, "question_limit")
    assert len(world.rows("questions")) == there + about_case


@pytest.mark.parametrize("path", ["/api/runs/run-nowhere/cases/case-one/questions", "case-three"])
def test_an_unknown_case_is_not_found(run_id: str, approver: Person, path: str) -> None:
    path = path if path.startswith("/") else questions_path(run_id, "three")

    assert refused(approver.get(path)) == (404, "not_found")
    assert refused(approver.post(path, {"question": TEXT})) == (404, "not_found")


@pytest.mark.parametrize("action", ["ask", "view"])
def test_the_table_of_actions_decides(
    world: World, run_id: str, approver: Person, monkeypatch: pytest.MonkeyPatch, action: str
) -> None:
    """Every role has both today, so the table has to change for this to be seen (D-20)."""
    monkeypatch.setitem(permissions._ALLOWED, action, frozenset({"admin"}))

    asked = approver.post(questions_path(run_id), {"question": TEXT})
    read = approver.get(questions_path(run_id))

    if action == "ask":
        assert refused(asked) == (403, "role")
        assert read.status_code == 200
        assert world.rows("questions") == []
    else:
        assert refused(read) == (403, "role")


def test_refusals_come_in_the_order_of_the_console(
    world: World, approver: Person, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Origin, type and size, session, body, role, the rest; each request is wrong later too."""
    monkeypatch.setitem(permissions._ALLOWED, "ask", frozenset({"admin"}))
    nowhere = questions_path("run-nowhere")
    cookie = {"Cookie": approver.headers["Cookie"]}
    json_type = {"Content-Type": "application/json"}
    origin = {"Origin": ORIGIN}

    def send(headers: dict[str, str], body: str) -> tuple[int, str]:
        """Send this and give the refusal."""
        return refused(world.client.post(nowhere, content=body, headers=headers))

    assert send({"Origin": "http://elsewhere.invalid"}, "{}") == (403, "origin")
    assert send(origin | {"Content-Type": "text/plain"}, "{}") == (415, "content_type")
    assert send(origin | json_type, "x" * 70_000) == (413, "too_large")
    assert send(origin | json_type, "{}") == (401, "signed_out")
    assert send(origin | json_type | cookie, "{}") == (422, "invalid")
    assert send(origin | json_type | cookie, '{"question": "Why?"}') == (403, "role")
    monkeypatch.undo()
    assert send(origin | json_type | cookie, '{"question": "Why?"}') == (404, "not_found")
    assert world.rows("questions") == []


# In a replay (AC-9)


@pytest.fixture
def replay(world: World, run_id: str) -> World:
    """The console of a data folder with an answered question, now in a replay."""
    (question_id,) = world.add_questions(1, run_id=run_id, case_id="case-one")
    assert question_id
    world.settings = world.settings.model_copy(update={"model_mode": "replay"})
    return world


def test_a_replay_says_that_it_is_off_and_shows_what_was_asked(replay: World, run_id: str) -> None:
    found = replay.sign_in("approver").get(questions_path(run_id))

    assert found.status_code == 200
    assert found.json()["off_reason"] == "replay"
    assert [one["answer"] for one in found.json()["questions"]] == ["Because."]
    assert set(found.json()) == {"off_reason", "left_case", "left_today", "questions"}


def test_a_replay_takes_no_question(replay: World, run_id: str) -> None:
    before = replay.rows("questions")

    answer = replay.sign_in("approver").post(questions_path(run_id), {"question": TEXT})

    assert refused(answer) == (409, "replay")
    assert replay.rows("questions") == before
    assert replay.rows(store.audit, action="question.ask") == []


def test_reading_writes_nothing(world: World, run_id: str, approver: Person) -> None:
    question_id = approver.post(questions_path(run_id), {"question": TEXT}).json()["id"]
    world.change(question_id, asked_at=1)
    before = world.question(question_id)
    with store.read_session(world.engine) as session:
        entries = session.scalar(sa.select(sa.func.count()).select_from(store.audit))

    approver.get(questions_path(run_id))

    assert world.question(question_id) == before
    assert len(world.rows(store.audit)) == entries
