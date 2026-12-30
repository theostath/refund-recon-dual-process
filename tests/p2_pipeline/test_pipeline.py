"""AC-P3, AC-P5, AC-P6: a real worker with the real language model, killed once on the way."""

import json
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import pytest
from p2_cases import CARD, EMAIL, IBAN, NOTES, PEOPLE, PHONE, READABLE_NOTES, REFERENCES
from p2_fake import INVENTED
from p2_support import World, database_leaks, leaks_in, strings, wait_until

from recon import store
from recon.domain import case_workflow_id

pytestmark = pytest.mark.integration

FINISHED = ("both", "one", "two", "clear", "doubted", "outside", "many")
HELD = ("hold1", "hold2")
SHOWN_NOTES = [
    "PERSON_1 called on 2 April. Write to EMAIL_1 or phone PHONE_1.",
    "PERSON_2 says that the airline cancelled the flight. Her card is CARD_1.",
    "PERSON_1 wants the money on IBAN_1. <b>Urgent</b>",
]
SHOWN_REFERENCES = [
    "Booked by PERSON_3 for two people",
    "Paid by PERSON_4",
    "Fare agreed with PERSON_5",
    "Refund requested by PERSON_1",
    "Settled by PERSON_6",
    "Dispute opened by PERSON_7",
    "Second booking of PERSON_8",
]


@dataclass
class Story:
    """What the worker did, and what was on the disk while it was dead."""

    world: World
    runs: dict[str, str]
    handle: str
    dead: dict[str, list[str]] = field(default_factory=dict)
    asked_before: list[dict[str, Any]] = field(default_factory=list)

    def row(self, name: str) -> dict[str, Any]:
        """The row of a case."""
        return self.world.case(self.runs[name], name)


@pytest.fixture(scope="session")
def story(worlds: Callable[..., World]) -> Story:
    """Every arm and kind of case; two calls are under way when the worker is killed.

    The second worker finds nobody in any text. So a case that it reduced once more would give the
    names away: it has to go on with what was saved.
    """
    world = worlds(*FINISHED, *HELD)
    runs = {name: world.start(name) for name in ("both", "clear", "doubted", "many", *HELD)}
    runs["one"] = world.evaluate("one", arm="system1")
    runs["two"] = world.evaluate("two", arm="system2")
    started = world.call("start_investigation", case_id="case-outside", request_id="p2")
    handle = started.json()["result"]["structuredContent"]["handle"]
    (row,) = world.rows(store.cases, case_id="case-outside")
    runs["outside"] = row["run_id"]
    made = Story(world, runs, handle)

    worker = world.start_worker("real")
    for name in FINISHED:
        world.wait(runs[name], name)
    wait_until(lambda: world.requests("hold1", "system1"), "the call to System 1")
    wait_until(lambda: len(world.requests("hold2", "system2")) == 2, "the call to System 2")
    worker.kill()
    made.dead = world.leaks()
    made.asked_before = world.requests()
    (world.folder / "release").touch()
    world.start_worker("nobody")
    for name in HELD:
        world.wait(runs[name], name)
    wait_until(lambda: "pending" not in world.outbox(runs["hold2"]), "the last spans")
    return made


def notes_of(request: dict[str, Any]) -> list[str]:
    """The notes in a request to any model."""
    body = request["body"]
    data = json.loads(body["messages"][1]["content"]) if "messages" in body else body["state"]
    return [note["text"] for note in data["untrusted_notes"]]


# Nothing gets out


def test_nothing_planted_is_anywhere_but_in_the_table_of_names(story: Story) -> None:
    assert story.world.sent(), "nothing went to Langfuse, so it was not tested"
    assert {one["purpose"] for one in story.world.requests()} == {
        "system1",
        "system2",
        "screen",
        "check",
    }
    assert story.world.leaks() == {}


def test_nothing_planted_was_on_the_disk_while_a_case_was_under_way(story: Story) -> None:
    """A finished workflow deletes some of its saved steps, so this looked before the end."""
    assert story.dead == {}


def test_only_one_column_has_the_names(story: Story) -> None:
    found = database_leaks(story.world.settings.app_db_path)

    assert set(found) == {"reductions.names"}


@pytest.fixture(scope="module")
def asked(worlds: Callable[..., World]) -> World:
    """A case that waits for a person, who has asked about it with everything that is planted.

    The scripted detector is enough: what it finds is not the question here.
    """
    made = worlds("one")
    run_id = made.start("one")
    made.start_worker("scripted")
    made.wait(run_id, "one")
    question_id = made.service.ask_question(
        actor=made.people["approver"],
        run_id=run_id,
        case_id="case-one",
        question=f"Did Jonas Halvorsen or Maria Lindqvist write from {EMAIL}, call from {PHONE}, "
        f"pay with {CARD} or give {IBAN}?",
    )
    wait_until(lambda: made.rows("questions", id=question_id)[0]["state"] != "queued", "the answer")
    wait_until(lambda: set(made.question_outbox(question_id)) == {"sent"}, "the spans")
    return made


def test_only_two_more_columns_have_the_names_of_a_question(asked: World) -> None:
    """The question as it was typed, and what the placeholders in its answer stand for."""
    found = database_leaks(asked.settings.app_db_path)

    assert set(found) == {"reductions.names", "questions.question", "questions.names"}
    for column in ("questions.question", "questions.names"):
        for value in (
            "jonas",
            "lindqvist",
            "306975550142",
            "4111111111111111",
            "gb29nwbk60161331926819",
        ):
            assert value in found[column], (column, value)


def test_no_name_of_a_question_gets_out(asked: World) -> None:
    (row,) = asked.rows("questions")
    assert (row["state"], row["kind"]) == ("answered", "not_in_records")  # the echo came back
    assert "PERSON_1" in row["answer"]
    (request,) = asked.requests(purpose="question")
    shown = json.loads(request["body"]["messages"][1]["content"])["untrusted_question"]
    assert shown == (
        "Did PERSON_1 or PERSON_2 write from EMAIL_1, call from PHONE_1, pay with CARD_1 "
        "or give IBAN_1?"
    )
    assert asked.leaks() == {}


def test_outside_programs_get_no_names_and_no_placeholders(story: Story) -> None:
    for answer in (
        story.world.call("get_investigation", handle=story.handle),
        story.world.call("get_case", case_id="case-outside"),
        story.world.call("list_cases"),
    ):
        assert answer.status_code == 200
        assert "error" not in answer.json()
        assert leaks_in(answer.text) == []
        assert "PERSON_" not in answer.text


# The evidence survives


def test_every_prompt_shows_the_same_placeholders(story: Story) -> None:
    requests = [one for one in story.world.requests() if one["purpose"] != "screen"]

    assert requests
    for request in requests:
        assert notes_of(request) == SHOWN_NOTES


def test_tools_and_the_screen_show_the_reference_texts_with_the_same_placeholders(
    story: Story,
) -> None:
    screens = Counter(
        one["body"]["state"]["untrusted_text"] for one in story.world.requests(purpose="screen")
    )
    last = json.dumps(story.world.requests("both", "system2")[-1]["body"])

    assert set(screens) == set(SHOWN_REFERENCES)
    for text in SHOWN_REFERENCES:
        assert text in last


def test_the_check_gets_statements_and_texts_with_the_same_placeholders(story: Story) -> None:
    (request,) = story.world.requests("both", "check")
    state = request["body"]["state"]

    assert [claim["statement"] for claim in state["claims"].values()] == SHOWN_NOTES
    texts = [entry["text"] for entry in state["untrusted_reference_texts"]]
    assert sorted(texts) == sorted(SHOWN_REFERENCES)


def test_claims_about_notes_pass_the_check(story: Story) -> None:
    for name in ("both", "outside", *HELD):
        row = story.row(name)
        assert row["state"] == "in_review"
        assert row["error"] is None
        assert row["check_result"]["status"] == "passed", name
        assert [claim.get("statement") for claim in row["proposal"]["claims"]] == [
            None,
            *SHOWN_NOTES,
        ]


def test_a_clear_match_still_closes_without_a_model(story: Story) -> None:
    assert story.row("clear")["state"] == "closed_match"
    assert story.world.requests("clear") == []


def test_what_the_table_keeps(story: Story) -> None:
    for name in ("both", "outside", *HELD):
        run_id = story.runs[name]
        (row,) = story.world.rows("reductions", run_id=run_id, case_id=f"case-{name}")
        assert row["names"] == PEOPLE
        assert row["created_at"] > 1_700_000_000_000
        case = row["reduced_case"]
        assert case["id"] == f"case-{name}"
        assert [note["text"] for note in case["notes"]] == SHOWN_NOTES
        assert case["booking"]["reference_text"] == SHOWN_REFERENCES[0]
        assert case["linked_bookings"][0]["reference_text"] == SHOWN_REFERENCES[-1]
        assert case["payment"]["amount_cents"] == 20_000


def test_every_examined_case_has_one_row(story: Story) -> None:
    found = Counter((row["run_id"], row["case_id"]) for row in story.world.rows("reductions"))

    assert found == {(run_id, f"case-{name}"): 1 for name, run_id in story.runs.items()}


def test_a_case_over_a_limit_goes_to_a_person_and_no_model(story: Story) -> None:
    (item,) = story.world.rows(store.review_items, run_id=story.runs["many"])

    assert item["cause"] == "input_limit"
    assert story.world.requests("many") == []


# A restart


def test_a_killed_case_goes_on_with_the_same_requests(story: Story) -> None:
    later = story.world.requests()[len(story.asked_before) :]

    first, again = story.world.requests("hold1", "system1")
    assert first["pid"] != again["pid"]
    assert first["body"] == again["body"]
    held, repeated = story.world.requests("hold2", "system2")[1:3]
    assert held["body"] == repeated["body"]
    assert {one["case"] for one in later} == {*HELD, ""}


def test_no_finished_call_is_made_twice(story: Story) -> None:
    for name in HELD:
        workflow_id = case_workflow_id(story.runs[name], f"case-{name}")
        attempts = story.world.rows(store.attempts, workflow_id=workflow_id)
        done = Counter(row["request_hash"] for row in attempts if row["status"] == "completed")
        assert done
        assert set(done.values()) == {1}
        # One call was under way when the worker died, and it alone was asked for again.
        assert len(attempts) == len(done) + 1
    assert len(story.world.requests("hold1", "system1")) == 2
    assert len(story.world.requests("hold2", "system1")) == 1


# People


@pytest.mark.parametrize("person", ["viewer", "operator", "approver"])
def test_people_see_names_in_the_proposal(story: Story, person: str) -> None:
    answer = story.world.get(f"/api/runs/{story.runs['both']}/cases/case-both", person)
    found = answer.json()

    explanation = found["proposal"]["explanation"]
    assert explanation == " | ".join([*READABLE_NOTES, INVENTED])
    statements = [claim.get("statement") for claim in found["proposal"]["claims"]]
    assert statements == [None, *READABLE_NOTES]


def test_people_see_names_in_the_claims_that_failed(story: Story) -> None:
    answer = story.world.get(f"/api/runs/{story.runs['doubted']}/cases/case-doubted")
    check = answer.json()["check"]

    assert check["status"] == "failed"
    assert [claim["statement"] for claim in check["failed_claims"]] == list(READABLE_NOTES)
    assert len(check["claim_scores"]) == 4


def test_people_see_the_original_notes_and_reference_texts(story: Story) -> None:
    answer = story.world.get(f"/api/runs/{story.runs['both']}/cases/case-both")
    case = answer.json()["refund_case"]

    assert [note["text"] for note in case["notes"]] == list(NOTES)
    assert case["booking"]["reference_text"] == REFERENCES["booking"]


def test_the_console_gives_no_placeholder_that_has_a_name(story: Story) -> None:
    for name in ("both", "doubted"):
        answer = story.world.get(f"/api/runs/{story.runs[name]}/cases/case-{name}")
        found = answer.json()
        shown = "\n".join([*strings(found["proposal"]), *strings(found["check"])])
        assert "PERSON_" not in shown.replace(INVENTED, "")
        assert IBAN in shown


def test_markup_in_a_note_stays_text(story: Story) -> None:
    """The page writes texts with `textContent` only, which `tests/t12_console` checks."""
    answer = story.world.get(f"/api/runs/{story.runs['both']}/cases/case-both")

    assert answer.headers["content-type"].split(";")[0] == "application/json"
    assert "<b>Urgent</b>" in answer.json()["proposal"]["explanation"]


def test_who_is_not_signed_in_gets_nothing(story: Story) -> None:
    answer = story.world.get(f"/api/runs/{story.runs['both']}/cases/case-both", None)

    assert answer.status_code == 401
    assert leaks_in(answer.text) == []
