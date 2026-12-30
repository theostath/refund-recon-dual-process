"""Q1: who may ask how much, what is open, and that only the asker reads a question."""

import pickle
import threading
import time
from collections.abc import Callable
from typing import Any

import pytest
import sqlalchemy as sa
from q1_support import MINUTE, NOON, World

from recon import service as services
from recon import store
from recon.config import Settings
from recon.permissions import PermissionDenied
from recon.service import Service

TEXT = "Why did this case come to me, and is Zebedee right?"
DAY = 24 * 60 * MINUTE


@pytest.fixture
def run_id(world: World, monkeypatch: pytest.MonkeyPatch) -> str:
    """A run of the cases `one` and `two`, at noon."""
    found = world.closed_run("one", "two")
    set_time(monkeypatch, NOON)
    return found


def set_time(monkeypatch: pytest.MonkeyPatch, milliseconds: int) -> None:
    """Set the time that the store reads."""
    monkeypatch.setattr(time, "time_ns", lambda: milliseconds * 1_000_000)


def own(world: World, run_id: str, name: str = "one", person: str = "approver") -> Any:  # noqa: ANN401
    """The questions that this person reads about a case."""
    with store.read_session(world.engine) as session:
        return store.read_questions(
            session,
            run_id=run_id,
            case_id=f"case-{name}",
            asked_by=world.people[person],
            limits=world.settings.questions,
        )


def left(world: World, run_id: str, name: str = "one", person: str = "approver") -> tuple[int, int]:
    """How many questions this person can still ask about a case, and today."""
    with store.read_session(world.engine) as session:
        found = store.questions_left(
            session,
            run_id=run_id,
            case_id=f"case-{name}",
            asked_by=world.people[person],
            limits=world.settings.questions,
        )
    return found.case, found.day


def fail(world: World, question_id: str, problem: str = "provider") -> bool:
    """End a question with a problem."""
    with store.write_session(world.engine) as session:
        return store.save_failure(session, question_id=question_id, problem=problem)


def answer(world: World, question_id: str, text: str = "It waits.") -> bool:
    """End a question with an answer."""
    with store.write_session(world.engine) as session:
        return store.save_answer(
            session,
            question_id=question_id,
            kind="answer",
            answer=text,
            sources=["status"],
            limits=world.settings.questions,
        )


# Asking


def test_a_question_is_saved_as_it_was_typed(world: World, run_id: str) -> None:
    question_id = world.ask(run_id, "one", f"  {TEXT}\n")

    row = world.question(question_id)
    expected = {
        "run_id": run_id,
        "case_id": "case-one",
        "asked_by": world.people["approver"],
        "asked_at": NOON,
        "question": TEXT,
        "state": "queued",
        "answer": None,
        "problem": None,
    }
    assert {key: row[key] for key in expected} == expected
    assert left(world, run_id) == (9, 39)


def test_the_audit_log_says_who_asked_about_what_and_not_the_text(
    world: World, run_id: str
) -> None:
    world.ask(run_id, "one", TEXT)

    (entry,) = world.rows(store.audit, action="question.ask")
    assert entry["actor"] == world.people["approver"]
    assert entry["target"] == f"case:{run_id}:case-one"
    assert entry["detail"] is None
    assert "Zebedee" not in str(world.rows(store.audit))


@pytest.mark.parametrize("text", ["", " \n\t ", "x" * 501])
def test_an_empty_or_too_long_question_is_refused(world: World, run_id: str, text: str) -> None:
    with pytest.raises(ValueError):
        world.ask(run_id, "one", text)
    assert world.rows("questions") == []


def test_a_question_of_500_characters_is_not_too_long(world: World, run_id: str) -> None:
    question_id = world.ask(run_id, "one", f" {'x' * 500} ")

    assert world.question(question_id)["question"] == "x" * 500


@pytest.mark.parametrize(
    ("wrong_run", "name"), [(True, "one"), (False, "nowhere")], ids=["run", "case"]
)
def test_a_case_that_the_run_does_not_have_is_not_found(
    world: World, run_id: str, wrong_run: bool, name: str
) -> None:
    with pytest.raises(store.NotFound):
        world.ask("run-nowhere" if wrong_run else run_id, name, TEXT)
    assert world.rows("questions") == []
    assert world.rows(store.audit, action="question.ask") == []


def test_the_command_line_may_not_ask(world: World, run_id: str) -> None:
    with pytest.raises(PermissionDenied):
        world.service.ask_question(
            actor="cli:local", run_id=run_id, case_id="case-one", question=TEXT
        )


def test_a_console_in_replay_takes_no_question(world: World, run_id: str) -> None:
    settings = Settings(**(world.changes | {"model_mode": "replay"}))
    service = Service(settings, cases=())
    try:
        with pytest.raises(services.QuestionsOff) as caught:
            service.ask_question(
                actor=world.people["approver"], run_id=run_id, case_id="case-one", question=TEXT
            )
    finally:
        service.close()
    assert caught.value.reason == "replay"
    assert world.rows("questions") == []


# One open question


@pytest.mark.parametrize("name", ["one", "two"])
def test_a_second_open_question_is_refused_on_any_case(
    world: World, run_id: str, name: str
) -> None:
    world.ask(run_id, "one", TEXT)

    with pytest.raises(store.QuestionOpen):
        world.ask(run_id, name, "And this?")
    world.ask(run_id, name, "And this?", person="viewer")  # somebody else can
    assert len(world.rows("questions")) == 2


@pytest.mark.parametrize("end", [fail, answer])
def test_after_the_end_of_one_the_next_can_be_asked(
    world: World, run_id: str, end: Callable[[World, str], bool]
) -> None:
    assert end(world, world.ask(run_id, "one", TEXT)) is True

    world.ask(run_id, "one", "And this?")


def test_a_question_is_open_for_ten_minutes(
    world: World, run_id: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    question_id = world.ask(run_id, "one", TEXT)

    set_time(monkeypatch, NOON + 10 * MINUTE - 1)
    assert own(world, run_id)[0].state == "queued"
    with pytest.raises(store.QuestionOpen):
        world.ask(run_id, "one", "And this?")

    set_time(monkeypatch, NOON + 10 * MINUTE)
    (old,) = own(world, run_id)
    assert (old.id, old.state, old.problem) == (question_id, "failed", "expired")
    assert left(world, run_id) == (10, 40)  # it made no call
    world.ask(run_id, "one", "And this?")
    assert [one.state for one in own(world, run_id)] == ["failed", "queued"]


def test_an_answer_that_comes_too_late_stays_away(
    world: World, run_id: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The page has said that the question failed."""
    question_id = world.ask(run_id, "one", TEXT)
    set_time(monkeypatch, NOON + 10 * MINUTE)

    assert answer(world, question_id) is False

    row = world.question(question_id)
    assert (row["state"], row["problem"], row["answer"]) == ("failed", "expired", None)


def test_a_question_ends_once(world: World, run_id: str) -> None:
    question_id = world.ask(run_id, "one", TEXT)
    assert answer(world, question_id, "The first.") is True
    before = world.question(question_id)

    assert answer(world, question_id, "The second.") is False
    assert fail(world, question_id) is False

    assert world.question(question_id) == before
    assert before["answered_at"] == NOON


# How many


def test_the_eleventh_question_about_a_case_is_refused(world: World, run_id: str) -> None:
    world.add_questions(9, run_id=run_id, case_id="case-one")
    assert left(world, run_id) == (1, 31)
    answer(world, world.ask(run_id, "one", "The tenth?"))

    with pytest.raises(store.QuestionLimit) as caught:
        world.ask(run_id, "one", "The eleventh?")

    assert caught.value.limit == "case"
    assert left(world, run_id) == (0, 30)
    assert left(world, run_id, "two") == (10, 30)
    assert left(world, run_id, person="viewer") == (10, 40)
    world.ask(run_id, "two", "Another case?")
    world.ask(run_id, "one", "Another person?", person="viewer")


def test_the_same_case_in_another_run_counts_for_itself(world: World, run_id: str) -> None:
    world.add_questions(10, run_id="run-before", case_id="case-one")

    assert left(world, run_id) == (10, 30)


def test_the_forty_first_question_of_a_day_is_refused(
    world: World, run_id: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    midnight = NOON - DAY // 2
    world.add_questions(5, asked_at=midnight - 1)  # yesterday
    world.add_questions(39, asked_at=midnight)
    assert left(world, run_id) == (10, 1)
    answer(world, world.ask(run_id, "one", "The fortieth?"))

    with pytest.raises(store.QuestionLimit) as caught:
        world.ask(run_id, "two", "The forty-first?")

    assert caught.value.limit == "day"
    assert left(world, run_id) == (9, 0)
    set_time(monkeypatch, midnight + DAY)
    assert left(world, run_id) == (9, 40)
    world.ask(run_id, "two", "Tomorrow?")


@pytest.mark.parametrize(
    ("there", "limit"),
    [({}, 1), ({"case": 9}, 10), ({"day": 39}, 40)],
    ids=["open", "case", "day"],
)
def test_of_two_that_arrive_at_once_one_is_refused(
    world: World, run_id: str, there: dict[str, int], limit: int
) -> None:
    world.add_questions(there.get("case", 0), run_id=run_id, case_id="case-one")
    world.add_questions(there.get("day", 0))
    together = threading.Barrier(2)
    found: list[object] = []

    def ask() -> None:
        """Ask at the same time as the other one."""
        together.wait(10)
        try:
            found.append(world.ask(run_id, "one", TEXT))
        except Exception as error:
            found.append(error)

    threads = [threading.Thread(target=ask) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)

    assert sorted(type(one).__name__ for one in found) in (
        ["QuestionOpen", "str"],
        ["QuestionLimit", "str"],
    )
    assert len(world.rows("questions")) == limit


@pytest.mark.parametrize(("called", "expected"), [(False, (10, 40)), (True, (9, 39))])
def test_a_failed_question_counts_only_if_it_made_a_call(
    world: World, run_id: str, called: bool, expected: tuple[int, int]
) -> None:
    question_id = world.ask(run_id, "one", TEXT)
    if called:
        world.add_attempt(f"question:{question_id}")
    fail(world, question_id)

    assert left(world, run_id) == expected


def test_failed_questions_without_a_call_never_stop_the_next(world: World, run_id: str) -> None:
    world.add_questions(
        41, run_id=run_id, case_id="case-one", state="failed", problem="no_key", answer=None
    )

    world.ask(run_id, "one", TEXT)


# Reading


def test_only_the_person_who_asked_reads_a_question(world: World, run_id: str) -> None:
    answer(world, world.ask(run_id, "one", TEXT))

    (mine,) = own(world, run_id)
    assert (mine.question, mine.state, mine.answer) == (TEXT, "answered", "It waits.")
    assert (tuple(mine.sources), mine.kind, mine.asked_at) == (("status",), "answer", NOON)
    for person in ("viewer", "operator", "senior", "admin"):
        assert own(world, run_id, person=person) == ()
    assert own(world, run_id, "two") == ()


def test_the_answer_is_read_with_the_names_and_saved_without(world: World, run_id: str) -> None:
    question_id = world.ask(run_id, "one", TEXT)
    world.change(question_id, names={"PERSON_1": "Zebedee", "PERSON_12": "Ann"})
    answer(world, question_id, "PERSON_12 wrote to PERSON_1.")

    assert own(world, run_id)[0].answer == "Ann wrote to Zebedee."
    assert world.question(question_id)["answer"] == "PERSON_12 wrote to PERSON_1."


def test_questions_come_oldest_first(
    world: World, run_id: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    for number in range(4):
        set_time(monkeypatch, NOON + number)
        answer(world, world.ask(run_id, "one", f"Question {number}?"))

    assert [one.question for one in own(world, run_id)] == [f"Question {n}?" for n in range(4)]


# For the worker


def test_a_question_waits_for_a_workflow_until_it_is_queued_or_ended(
    world: World, run_id: str
) -> None:
    ids = world.add_questions(4, run_id=run_id, state="queued", answer=None, asked_at=1)
    with store.write_session(world.engine) as session:
        store.mark_question_queued(session, question_id=ids[1])
    fail(world, ids[2])

    with store.read_session(world.engine) as session:
        assert store.questions_without_workflow(session) == (ids[0], ids[3])


def test_the_questions_to_show_are_those_of_runs_that_may_be_shown(
    world: World, run_id: str
) -> None:
    old = world.closed_run("two", reduce_personal_data=False)
    shown = world.add_questions(1, run_id=run_id, case_id="case-one")
    world.add_questions(1, run_id=old, case_id="case-two")

    with store.read_session(world.engine) as session:
        assert store.questions_to_show(session) == set(shown)


def test_the_errors_survive_pickling() -> None:
    for error in (store.QuestionOpen("open"), store.QuestionLimit("day")):
        again = pickle.loads(pickle.dumps(error))  # noqa: S301 - our own
        assert (type(again), str(again)) == (type(error), str(error))
        assert getattr(again, "limit", None) == getattr(error, "limit", None)


def test_an_existing_database_gets_the_table(world: World) -> None:
    with world.engine.begin() as connection:
        connection.exec_driver_sql("DROP TABLE questions")

    store.init_db(world.engine)

    assert "questions" in sa.inspect(world.engine).get_table_names()
