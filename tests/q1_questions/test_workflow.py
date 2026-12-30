"""Q5: the worker answers a question once, or says why not, and touches nothing of the case.

One worker with the scripted detector serves most tests; whoever needs another one makes it. Each
test asks as a person who has no open question, and tells the provider what to say next.
"""

import contextlib
import json
import sqlite3
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

import pytest
import sqlalchemy as sa
from dbos import DBOSClient
from p2_cases import EMAIL, PHONE
from p2_support import leaks_in, readable, wait_until
from q1_fake import DOWN
from q1_support import DOLLAR, GOOD, MINUTE, World, data_of
from q1_worker import CRASH, RELEASED, STOP

from recon import store
from recon.domain import Decision
from recon.telemetry import open_store, outbox_table, span_table
from recon.workflows import WorkQueue, stop_old_work

pytestmark = pytest.mark.integration

QUESTION = f"Can Jonas Halvorsen be reached at {PHONE} or {EMAIL}?"
REDUCED = "Can PERSON_1 be reached at PHONE_1 or EMAIL_1?"
NAMED = {
    "kind": "answer",
    "text": "PERSON_1 can be reached at PHONE_1.",
    "sources": ["note-1-one"],
}
TRUSTED = {
    "case_id",
    "run_id",
    "as_of",
    "records",
    "facts",
    "candidates",
    "status",
    "system1",
    "system2",
    "check",
    "safety_rules",
    "decisions",
}
UNTRUSTED = {
    "untrusted_notes",
    "untrusted_system2_text",
    "untrusted_earlier_questions",
    "untrusted_question",
}
WRONG = {"kind": "answer", "text": "It cost $0.75.", "sources": ["status"]}


@dataclass
class Shared:
    """A data folder with a worker, and a run whose cases wait for a person."""

    world: World
    run_id: str


@pytest.fixture(scope="module")
def shared(worlds: Callable[..., World]) -> Shared:
    """`one` has a proposal of System 2; `many` has too many notes for a model. The check
    refuses the claims about `doubted`."""
    names = ("one", "many", "two", "three", "doubted")
    world = worlds(*names, "gone")
    run_id = world.start(*names)
    world.start_worker()
    for name in names:
        assert world.wait(run_id, name)["state"] == "in_review"
    return Shared(world, run_id)


def outcome(world: World, question_id: str) -> tuple[Any, Any, Any]:
    """How a question ended: its state, its problem and its answer."""
    row = world.ended(question_id)
    return row["state"], row["problem"], row["answer"]


def rest_of(world: World) -> dict[str, list[dict[str, Any]]]:
    """Everything in the application database but the questions, their calls and the audit log."""
    tables = set(store.metadata.tables) - {"questions", "attempts", "audit", "sessions"}
    found = {name: world.rows(name) for name in sorted(tables)}
    found["attempts"] = [r for r in world.rows("attempts") if r["purpose"] != "question"]
    kept = {row["id"] for row in found["attempts"]}
    found["call_times"] = [row for row in found["call_times"] if row["attempt_id"] in kept]
    return found


@contextlib.contextmanager
def trigger(world: World, sql: str) -> Iterator[None]:
    """A database that refuses something for as long as this lasts."""
    with world.engine.begin() as connection:
        connection.exec_driver_sql(f"CREATE TRIGGER refuse {sql}")
    try:
        yield
    finally:
        with world.engine.begin() as connection:
            connection.exec_driver_sql("DROP TRIGGER refuse")


# An answer


def test_a_question_gets_an_answer_and_the_case_stays_as_it_was(shared: Shared) -> None:
    """AC-2: the row, the cost, the calls and the crash points."""
    world = shared.world
    world.service.arm_crash_point(
        actor=world.people["operator"], name="mid_model_call", case_id="case-one", system="system2"
    )
    before = rest_of(world)
    world.replies(NAMED)

    question_id = world.ask(shared.run_id, "one", QUESTION)

    row = world.ended(question_id)
    assert (row["state"], row["kind"], row["problem"]) == ("answered", "answer", None)
    assert row["answer"] == NAMED["text"]
    assert row["sources"] == ["note-1-one"]
    assert row["names"]["PERSON_1"] == "Jonas Halvorsen"
    assert row["asked_at"] <= row["case_read_at"] <= row["answered_at"]
    with store.read_session(world.engine) as session:
        (read,) = store.read_questions(
            session,
            run_id=shared.run_id,
            case_id="case-one",
            asked_by=world.people["approver"],
            limits=world.settings.questions,
        )
    assert read.answer == f"Jonas Halvorsen can be reached at {PHONE}."
    assert rest_of(world) == before
    assert before["crash_points"][-1]["cleared_at"] is None
    with world.engine.begin() as connection:
        connection.exec_driver_sql("DELETE FROM crash_points")


def test_the_call_names_no_case_and_has_the_settings_of_d1(shared: Shared) -> None:
    world = shared.world
    world.replies(GOOD)

    question_id = world.ask(shared.run_id, "one", QUESTION, "viewer")

    assert outcome(world, question_id) == ("answered", None, GOOD["text"])
    (attempt,) = world.rows("attempts", workflow_id=f"question:{question_id}")
    assert (attempt["purpose"], attempt["mode"]) == ("question", "live")
    assert (attempt["run_id"], attempt["case_id"], attempt["client_id"]) == (None, None, None)
    body = world.about_questions()[-1]
    assert body["model"] == "anthropic/claude-haiku-5.5"
    assert body["max_tokens"] == 2_500
    assert body["reasoning"]["effort"] == "low"
    assert not body.get("tools")
    assert world.workflow_status(f"question:{question_id}") in ("PENDING", "SUCCESS")


def test_the_prompt_has_the_case_reduced_and_says_what_is_untrusted(shared: Shared) -> None:
    world = shared.world
    world.replies(GOOD)

    world.ended(world.ask(shared.run_id, "one", QUESTION, "operator"))

    data = data_of(world.about_questions()[-1])
    assert data["untrusted_question"] == REDUCED
    assert (data["case_id"], data["run_id"]) == ("case-one", shared.run_id)
    assert data["records"]["payment"]["id"] == "payment-one"
    assert [note["id"] for note in data["untrusted_notes"]] == [f"note-{n}-one" for n in (1, 2, 3)]
    assert data["untrusted_notes"][0]["text"].startswith("PERSON_1 called on 2 April.")
    assert "PERSON_1 called on 2 April." in data["untrusted_system2_text"]["explanation"]
    assert len(data["untrusted_system2_text"]["claims"]) == 3
    assert data["untrusted_earlier_questions"] == []
    assert data["decisions"] == []
    assert set(data) == TRUSTED | UNTRUSTED
    for key in ("facts", "candidates", "status", "system1", "system2", "check"):
        assert data[key], key
    trusted = json.dumps({k: v for k, v in data.items() if not k.startswith("untrusted_")})
    assert "$" in trusted  # what the case cost, which D-15 can compare
    assert "called on 2 April" not in trusted
    assert "in_review" in trusted
    everything = json.dumps(world.about_questions()[-1])
    assert "Booked by" not in everything  # a reference text, reduced or not
    assert "Second booking of" not in everything


def test_claims_that_the_check_refused_are_shown_as_untrusted(shared: Shared) -> None:
    world = shared.world
    world.replies(GOOD)

    world.ended(world.ask(shared.run_id, "doubted", "What failed?", "viewer"))

    found = data_of(world.about_questions()[-1])["untrusted_system2_text"]["failed_claims"]
    assert len(found) == 3
    assert found[0].startswith("PERSON_1 called on 2 April.")


def test_a_phone_of_an_earlier_question_stays_hidden_without_its_cue_word(shared: Shared) -> None:
    """Ten digits are a phone only after a word such as "call".

    That word stands in the first question, which no longer goes along at the end. Only the names
    saved with the second one still say that its number is a phone.
    """
    world = shared.world
    number = "6912345678"
    texts = (f"Shall I call {number}?", f"Is {number} the right number?", "Why?", "And then?")
    count = len(world.about_questions())
    for text in (*texts, "The last?"):
        world.replies(GOOD)
        row = world.ended(world.ask(shared.run_id, "doubted", text, "operator"))
        assert row["state"] == "answered"

    asked = world.about_questions()[count:]
    assert [data_of(body)["untrusted_question"] for body in asked[:2]] == [
        "Shall I call PHONE_2?",
        "Is PHONE_2 the right number?",
    ]
    earlier = data_of(asked[-1])["untrusted_earlier_questions"]
    assert [pair["question"] for pair in earlier] == [
        "Is PHONE_2 the right number?",
        "Why?",
        "And then?",
    ]
    assert number not in json.dumps(asked)


def test_a_decision_is_shown_with_a_role_and_without_a_person(shared: Shared) -> None:
    world = shared.world
    (item,) = world.rows(store.review_items, run_id=shared.run_id, case_id="case-two")
    world.service.decide(
        actor=world.people["approver"], review_item_id=item["id"], decision=Decision(kind="reject")
    )
    wait_until(
        lambda: world.case(shared.run_id, "two")["state"] == "closed_rejected", "the rejection"
    )
    world.replies(GOOD | {"sources": ["decisions"]})

    row = world.ended(world.ask(shared.run_id, "two", "Who decided?", "senior"))

    assert (row["state"], row["sources"]) == ("answered", ["decisions"])
    body = json.dumps(world.about_questions()[-1])
    (decision,) = data_of(world.about_questions()[-1])["decisions"]
    assert decision["role"] == "approver"
    for person in world.people.values():
        assert person not in body
        assert person.removeprefix("user:") not in body


def test_the_last_three_answered_questions_of_the_same_person_go_along(shared: Shared) -> None:
    world = shared.world
    run_id = shared.run_id
    world.replies(GOOD, GOOD, NAMED | {"sources": ["note-1-three"]}, GOOD, GOOD, GOOD)
    world.ended(world.ask(run_id, "three", "Somebody else asks?", "viewer"))
    for text in ("The first?", QUESTION, "The third?", "The fourth?"):
        world.ended(world.ask(run_id, "three", text, "admin"))
    (failed,) = world.add_questions(
        1,
        run_id=run_id,
        case_id="case-three",
        asked_by=world.people["admin"],
        state="failed",
        problem="provider",
        answer=None,
        question="The failed one?",
    )

    world.ended(world.ask(run_id, "three", "And the second one?", "admin"))

    assert world.question(failed)["state"] == "failed"
    data = data_of(world.about_questions()[-1])
    assert data["untrusted_question"] == "And the second one?"
    assert data["untrusted_earlier_questions"] == [
        {"question": REDUCED, "answer": NAMED["text"]},
        {"question": "The third?", "answer": GOOD["text"]},
        {"question": "The fourth?", "answer": GOOD["text"]},
    ]


# An answer that code refuses


@pytest.mark.parametrize(
    "refused",
    [WRONG, {"raw": "not JSON"}, {"raw": '{"kind": "ans', "cut_off": True}],
    ids=["value", "malformed", "cut off"],
)
def test_a_refused_answer_gets_one_more_try(shared: Shared, refused: dict[str, Any]) -> None:
    world = shared.world
    count = len(world.about_questions())
    world.replies(refused, GOOD)

    question_id = world.ask(shared.run_id, "one", "Why?", "senior")

    assert outcome(world, question_id) == ("answered", None, GOOD["text"])
    first, second = world.about_questions()[count:]
    assert second["messages"][:2] == first["messages"]
    assert len(second["messages"]) > 2
    assert second["messages"][-1]["role"] == "user"


@pytest.mark.parametrize(
    ("first", "second"),
    [(WRONG, WRONG), ({"raw": "not JSON"}, WRONG), (WRONG, {"raw": "{}", "cut_off": True})],
    ids=["twice", "malformed, then a value", "a value, then cut off"],
)
def test_after_the_second_one_there_is_no_answer(
    shared: Shared, first: dict[str, Any], second: dict[str, Any]
) -> None:
    """AC-7. The text that failed is not in the row either."""
    world = shared.world
    count = len(world.about_questions())
    world.replies(first, second)

    question_id = world.ask(shared.run_id, "two", "What did it cost?", "viewer")

    assert outcome(world, question_id) == ("failed", "no_reliable_answer", None)
    assert "$0.75" not in str(world.question(question_id))
    assert len(world.about_questions()) == count + 2


# Every other problem


def ends_without_a_call(world: World, question_id: str, problem: str) -> None:
    """The question ends with this problem, and nobody was asked."""
    count = len(world.about_questions())
    assert outcome(world, question_id) == ("failed", problem, None)
    assert world.question(question_id)["answered_at"] is not None
    assert len(world.about_questions()) == count
    assert world.rows("attempts", workflow_id=f"question:{question_id}") == []


def test_a_provider_that_fails_twice_ends_the_question(shared: Shared) -> None:
    world = shared.world
    count = len(world.about_questions())
    world.replies({"status": 503}, {"status": 503})

    question_id = world.ask(shared.run_id, "one", "Why?", "admin")

    assert outcome(world, question_id) == ("failed", "provider", None)
    assert len(world.about_questions()) == count + 2


def test_one_failure_of_the_provider_is_tried_again(shared: Shared) -> None:
    world = shared.world
    world.replies({"status": 503}, GOOD)

    question_id = world.ask(shared.run_id, "one", "Why?", "admin")

    assert outcome(world, question_id) == ("answered", None, GOOD["text"])


def test_a_case_over_the_limits_of_its_input_is_shown_to_no_model(shared: Shared) -> None:
    """The review's example. The case went to a person because no model may get it."""
    question_id = shared.world.ask(shared.run_id, "many", "Why?", "admin")

    ends_without_a_call(shared.world, question_id, "input_limit")


def test_a_run_from_before_the_reduction_is_shown_to_no_model(shared: Shared) -> None:
    run_id = shared.world.closed_run("gone", reduce_personal_data=False)

    ends_without_a_call(
        shared.world, shared.world.ask(run_id, "gone", "Why?", "admin"), "not_shown_to_models"
    )


def test_a_case_that_the_worker_does_not_have(shared: Shared) -> None:
    run_id = shared.world.closed_run("elsewhere")

    ends_without_a_call(
        shared.world, shared.world.ask(run_id, "elsewhere", "Why?", "admin"), "unknown_case"
    )


def test_a_prompt_that_is_too_large_is_not_sent(shared: Shared) -> None:
    world = shared.world
    (item,) = world.rows(store.review_items, run_id=shared.run_id, case_id="case-three")
    for table, where in (
        (store.cases, store.cases.c.case_id == "case-three"),
        (store.review_items, store.review_items.c.id == item["id"]),
    ):
        with store.write_session(world.engine) as session:
            long = item["proposal"] | {"explanation": "It is long. " * 10_000}
            session.execute(sa.update(table).where(where).values(proposal=long))

    question_id = world.ask(shared.run_id, "three", "Why?", "operator")

    ends_without_a_call(world, question_id, "too_large")


@pytest.mark.parametrize(
    ("purpose", "cost"), [("question", DOLLAR // 2), ("final", 5 * DOLLAR)], ids=["own", "whole"]
)
def test_a_budget_that_is_used_up(shared: Shared, purpose: str, cost: int) -> None:
    world = shared.world
    world.add_attempt("earlier:1", purpose=purpose, cost_nusd=cost)
    try:
        question_id = world.ask(shared.run_id, "two", "Why?", "operator")
        ends_without_a_call(world, question_id, "budget")
    finally:
        with world.engine.begin() as connection:
            connection.exec_driver_sql("DELETE FROM attempts WHERE workflow_id = 'earlier:1'")


def test_a_question_that_nobody_took_in_ten_minutes(shared: Shared) -> None:
    """AC-11. The worker finds it without a workflow, as after a console that died."""
    world = shared.world
    with store.write_session(world.engine) as session:
        question_id = store.save_question(
            session,
            run_id=shared.run_id,
            case_id="case-two",
            asked_by=world.people["operator"],
            question="Why?",
            limits=world.settings.questions,
        )
        session.execute(
            sa.update(store.questions)
            .where(store.questions.c.id == question_id)
            .values(asked_at=store.questions.c.asked_at - 10 * MINUTE)
        )

    ends_without_a_call(world, question_id, "expired")


def test_a_question_that_a_console_saved_and_did_not_queue_is_answered(shared: Shared) -> None:
    world = shared.world
    world.replies(GOOD)
    with store.write_session(world.engine) as session:
        question_id = store.save_question(
            session,
            run_id=shared.run_id,
            case_id="case-two",
            asked_by=world.people["operator"],
            question="Why?",
            limits=world.settings.questions,
        )

    assert outcome(world, question_id) == ("answered", None, GOOD["text"])


def test_an_unexpected_error_ends_the_question_and_quotes_nothing(shared: Shared) -> None:
    """The errors of SQLAlchemy have the row in them, and DBOS keeps errors."""
    world = shared.world
    with trigger(
        world,
        "BEFORE UPDATE OF names ON questions WHEN NEW.names IS NOT NULL "
        "BEGIN SELECT RAISE(ABORT, 'no'); END",
    ):
        question_id = world.ask(shared.run_id, "two", QUESTION, "operator")
        ends_without_a_call(world, question_id, "internal")

    assert world.leaks() == {}


# Workers of another kind


@pytest.mark.parametrize(
    ("detector", "settings", "problem"),
    [
        ("scripted", {"openrouter_api_key": None}, "no_key"),
        ("scripted", {"model_mode": "replay"}, "replay"),
        ("broken", {}, "detector"),
    ],
    ids=["no_key", "replay", "detector"],
)
def test_a_worker_that_cannot_ask(
    worlds: Callable[..., World], detector: str, settings: dict[str, Any], problem: str
) -> None:
    world = worlds("one")
    question_id = world.ask(world.closed_run("one"), "one", QUESTION)

    world.start_worker(detector, **settings)

    ends_without_a_call(world, question_id, problem)
    assert world.leaks() == {}


def test_a_paused_provider_ends_a_question_at_once(worlds: Callable[..., World]) -> None:
    """Failures of a case pause it. The provider then hears nothing about the question."""
    world = worlds("down", limits={"provider_failures": 1, "model_attempts": 1})
    (world.folder / DOWN).touch()
    run_id = world.start("down")
    world.start_worker()
    assert world.wait(run_id, "down")["state"] == "in_review"
    assert len(world.requests(purpose="system2")) == 1

    question_id = world.ask(run_id, "down", "Why?")

    ends_without_a_call(world, question_id, "provider")


def test_two_questions_are_answered_at_once_and_no_more(worlds: Callable[..., World]) -> None:
    world = worlds("one")
    run_id = world.closed_run("one")
    world.replies(*(GOOD | {"hold": "go"} for _ in range(4)))
    asked = [world.ask(run_id, "one", "Why?", p) for p in ("viewer", "approver", "senior", "admin")]
    world.start_worker()
    wait_until(lambda: len(world.about_questions()) == 2, "two requests")

    (world.folder / "go").touch()

    assert [outcome(world, one)[0] for one in asked] == ["answered"] * 4
    assert world.most_together() == 2


# Crashes (AC-6)


def reject(world: World, run_id: str) -> None:
    """The case moves on: somebody decides it, so its state in a new prompt would be another."""
    (item,) = world.rows(store.review_items, run_id=run_id)
    world.service.decide(
        actor=world.people["senior"], review_item_id=item["id"], decision=Decision(kind="reject")
    )


@pytest.fixture(scope="module")
def waiting(worlds: Callable[..., World]) -> Callable[[], tuple[World, str]]:
    """Make a data folder with a running worker and a case that waits for a person."""

    def make() -> tuple[World, str]:
        """The folder and the run."""
        world = worlds("one")
        run_id = world.start("one")
        world.start_worker()
        world.wait(run_id, "one")
        return world, run_id

    return make


@pytest.mark.parametrize("moved_on", [False, True], ids=["same case", "decided meanwhile"])
def test_a_worker_killed_during_the_call_answers_after_its_restart(
    waiting: Callable[[], tuple[World, str]], moved_on: bool
) -> None:
    """The second worker finds no names, so a prompt that it made itself would give them away."""
    world, run_id = waiting()
    world.replies(NAMED | {"hold": "never"}, NAMED)
    question_id = world.ask(run_id, "one", QUESTION)
    wait_until(lambda: len(world.about_questions()) == 1, "the call")
    world.workers[-1].kill()
    read_at = world.question(question_id)["case_read_at"]
    assert world.question(question_id)["state"] == "queued"
    assert world.leaks() == {}
    if moved_on:
        reject(world, run_id)

    world.start_worker("nobody")

    assert outcome(world, question_id) == ("answered", None, NAMED["text"])
    first, second = world.about_questions()
    assert second == first
    assert world.question(question_id)["case_read_at"] == read_at
    assert len(world.rows("questions")) == 1
    assert world.leaks() == {}


@pytest.mark.parametrize("moved_on", [False, True], ids=["same case", "decided meanwhile"])
def test_a_saved_answer_is_not_paid_twice(
    waiting: Callable[[], tuple[World, str]], moved_on: bool
) -> None:
    """The worker dies after the attempt was saved and before DBOS noted the step."""
    world, run_id = waiting()
    world.replies(NAMED, WRONG)
    (world.folder / CRASH).touch()
    question_id = world.ask(run_id, "one", QUESTION)
    assert world.workers[-1].exit_code() == 9
    (attempt,) = world.rows("attempts", purpose="question")
    assert attempt["status"] == "completed"
    assert world.question(question_id)["state"] == "queued"
    if moved_on:
        reject(world, run_id)

    world.start_worker("nobody")

    assert outcome(world, question_id) == ("answered", None, NAMED["text"])
    assert len(world.about_questions()) == 1
    assert world.rows("attempts", purpose="question") == [attempt]
    wait_until(lambda: set(world.question_outbox(question_id)) == {"sent"}, "the spans")
    assert world.leaks() == {}


def test_a_worker_that_is_asked_to_stop_leaves_the_question_to_the_next(
    waiting: Callable[[], tuple[World, str]],
) -> None:
    """D-10: only this leaves a question open. The answer that it was waiting for is not lost."""
    world, run_id = waiting()
    world.replies(NAMED | {"hold": RELEASED}, WRONG)
    question_id = world.ask(run_id, "one", QUESTION)
    wait_until(lambda: len(world.about_questions()) == 1, "the call")

    (world.folder / STOP).touch()

    assert world.workers[-1].exit_code() == 0
    assert world.question(question_id)["state"] == "queued"
    world.start_worker("nobody")
    assert outcome(world, question_id) == ("answered", None, NAMED["text"])
    assert len(world.about_questions()) == 1


# Spans


def test_the_span_of_a_question_names_no_run_and_no_case(shared: Shared) -> None:
    world = shared.world
    world.replies(NAMED)
    question_id = world.ask(shared.run_id, "one", QUESTION, "operator")
    world.ended(question_id)
    wait_until(lambda: set(world.question_outbox(question_id)) == {"sent"}, "the spans")

    with contextlib.closing(sqlite3.connect(world.settings.telemetry_db_path)) as connection:
        rows = connection.execute(
            "SELECT run_id, case_id, body FROM spans WHERE workflow_id = ?",
            (f"question:{question_id}",),
        ).fetchall()

    assert rows
    assert {(run, case) for run, case, _ in rows} == {(None, None)}
    assert leaks_in(b"".join(body for *_, body in rows)) == []


@pytest.mark.parametrize("state", ["pending", "sending"])
def test_a_start_lets_go_the_spans_of_questions_that_may_be_shown(world: World, state: str) -> None:
    shown = world.closed_run("one")
    old = world.closed_run("two", reduce_personal_data=False)
    (good,) = world.add_questions(1, run_id=shown, case_id="case-one")
    (bad,) = world.add_questions(1, run_id=old, case_id="case-two")
    ids = (f"question:{good}", f"question:{bad}", f"question:{'f' * 32}")
    telemetry = open_store(world.settings.telemetry_db_path)
    with telemetry.begin() as connection:
        for number, workflow_id in enumerate(ids, 1):
            connection.execute(
                sa.insert(span_table).values(
                    id=number,
                    scope="s",
                    workflow_id=workflow_id,
                    attempt_id=f"attempt-{number}",
                    body=b"",
                )
            )
            connection.execute(sa.insert(outbox_table).values(span=number, state=state))
    work = WorkQueue(world.settings, world.engine)
    try:
        stop_old_work(world.engine, telemetry, work)
        with telemetry.connect() as connection:
            query = sa.select(outbox_table.c.state).order_by(outbox_table.c.span)
            assert list(connection.scalars(query)) == [state, "failed", "failed"]
    finally:
        work.close()
        telemetry.dispose()


# Nothing gets out (AC-3). Last, so that it looks at everything that the tests above left behind.


def test_nothing_planted_is_anywhere_but_where_people_read_it(shared: Shared) -> None:
    """The three databases, every request, every span, and what the worker printed."""
    assert shared.world.about_questions()
    assert shared.world.sent()
    assert shared.world.leaks() == {}


def test_dbos_has_the_id_of_a_question_and_no_text_as_it_was_typed(shared: Shared) -> None:
    world = shared.world
    typed = "Does ann.of.nowhere@example.com know the word xylophone?"
    world.replies(GOOD)
    question_id = world.ask(shared.run_id, "two", typed, "approver")
    world.ended(question_id)

    client = DBOSClient(
        system_database_url=f"sqlite:///{world.settings.dbos_db_path.as_posix()}",
        retry_connection_errors=False,
    )
    try:
        (found,) = client.list_workflows(workflow_ids=[f"question:{question_id}"])
    finally:
        client.destroy()
    with contextlib.closing(sqlite3.connect(world.settings.dbos_db_path)) as connection:
        dump = "\n".join(connection.iterdump())
    assert (found.name, found.queue_name) == ("answer_question", "questions")
    assert found.input is not None
    assert (tuple(found.input["args"]), found.input["kwargs"]) == ((question_id,), {})
    assert "xylophone" in readable(dump)  # the reduced question, so this search can find a text
    assert "ann.of.nowhere" not in readable(dump)
