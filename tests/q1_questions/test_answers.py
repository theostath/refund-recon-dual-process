"""Q3: what a request shows, and which answers code refuses (D-4, D-14 to D-16)."""

import importlib
import json
from types import ModuleType
from typing import Any

import pytest
from p2_cases import make_case
from p2_worker import make_detector
from pydantic import ValidationError

from recon.check import evidence
from recon.facts import compute_facts
from recon.privacy import reduce_case

CASE_ID, RUN_ID = "case-07e5ff12", "run-5b1c2d3e4f"
EURO = "\u20ac"
FIXED = ("status", "decisions", "system1", "system2", "check", "safety_rules", "facts")


@pytest.fixture
def questions() -> ModuleType:
    """The module of this task. Imported here, so that only these tests fail without it."""
    return importlib.import_module("recon.questions")


@pytest.fixture
def prompt(questions: ModuleType) -> Any:  # noqa: ANN401 - `QuestionPrompt`
    """The prompt about a case that waits for a person.

    Every text that is not trusted has values of its own, which the rest of the prompt lacks.
    """
    case = reduce_case(
        make_case("one").model_copy(update={"id": CASE_ID}), make_detector("scripted")
    ).case
    shown = evidence(case, compute_facts(case))
    return questions.QuestionPrompt(
        case=case,
        trusted={
            "case_id": CASE_ID,
            "run_id": RUN_ID,
            **{key: shown[key] for key in ("records", "facts", "candidates")},
            "status": {
                "state": "in_review",
                "waiting_since": "2026-06-02T14:05:31Z",
                "cost": "$0.0132",
                "high_value_limit": f"{EURO}500",
            },
            "decisions": [],
            "system1": {"confidence": 0.2, "thresholds": {"confidence": 0.65}},
            "system2": {"cost": "$0.0120"},
            "check": {"score": 0.9712},
            "safety_rules": [],
        },
        untrusted={
            "untrusted_notes": [{"id": note.id, "text": note.text} for note in case.notes],
            "untrusted_system2_text": {
                "explanation": f"The airline owes {EURO}777, which is 61% of $0.61, since 07:07.",
                "claims": ["PERSON_7 wrote on 3 July 2026."],
                "failed_claims": [],
            },
            "untrusted_earlier_questions": [
                {"question": f"Was it {EURO}555?", "answer": f"No record shows {EURO}555 or $0.55."}
            ],
            "untrusted_question": f"Was it {EURO}999, $0.75, 97.5%, 23:59 or PERSON_9?",
        },
    )


def problem(questions: ModuleType, prompt: Any, text: str, kind: str, *sources: str) -> str | None:  # noqa: ANN401
    """What code says about an answer."""
    answer = questions.QuestionAnswer(kind=kind, text=text, sources=list(sources))
    found: str | None = questions.answer_problem(answer, prompt)
    assert found is None or found.strip()
    return found


# The form of an answer (D-14)


@pytest.mark.parametrize(
    "change",
    [
        {"text": ""},
        {"text": "x" * 1_201},
        {"sources": ["status"] * 9},
        {"kind": "opinion"},
        {"sources": None},
        {"advice": "Approve it."},
    ],
    ids=["empty", "long", "sources", "kind", "none", "more"],
)
def test_a_malformed_answer_is_refused(questions: ModuleType, change: dict[str, Any]) -> None:
    good = {"kind": "answer", "text": "x" * 1_200, "sources": ["status"] * 8}
    questions.QuestionAnswer.model_validate(good)

    with pytest.raises(ValidationError):
        questions.QuestionAnswer.model_validate(good | change)


def test_five_sentences_are_enough(questions: ModuleType, prompt: Any) -> None:  # noqa: ANN401
    one = "The case waits for a person. "

    assert problem(questions, prompt, (one * 5).strip(), "answer", "status") is None
    assert problem(questions, prompt, (one * 6).strip(), "answer", "status") is not None


# (1) Sources


@pytest.mark.parametrize("source", [*FIXED, "payment-one", "note-2-one", "linked-one"])
def test_an_answer_may_name_every_source_that_there_is(
    questions: ModuleType,
    prompt: Any,  # noqa: ANN401
    source: str,
) -> None:
    assert problem(questions, prompt, "The case waits for a person.", "answer", source) is None


def test_an_answer_needs_a_source(questions: ModuleType, prompt: Any) -> None:  # noqa: ANN401
    text = "The case waits for a person."

    assert problem(questions, prompt, text, "answer") is not None
    for kind in ("not_in_records", "no_advice", "off_topic"):
        assert problem(questions, prompt, text, kind) is None


@pytest.mark.parametrize("source", ["note-9-one", "payment-two", "Status", "", "untrusted_notes"])
@pytest.mark.parametrize("kind", ["answer", "not_in_records", "no_advice", "off_topic"])
def test_every_source_of_every_kind_exists(
    questions: ModuleType,
    prompt: Any,  # noqa: ANN401
    kind: str,
    source: str,
) -> None:
    text = "The case waits for a person."

    assert problem(questions, prompt, text, kind, "status", source) is not None


# (2) and (3) Values


@pytest.mark.parametrize(
    "text",
    [
        f"The customer paid {EURO}200.00 and got {EURO}120.00 back.",
        f"That is {EURO}80.00 less than the payment.",
        "The refund was on 7 April 2026.",
        "PERSON_2 says that the airline cancelled the flight.",
        "The payment is payment-one.",
        "The three systems cost $0.0132.",
        "The three systems cost $0.01320.",
        "System 2 cost $0.012.",
        "The check gave 97%.",
        "The check gave 97.1%.",
        "The check gave 97%, and System 1 was 20% sure where 65% was needed.",
        "System 1 had a confidence of 20%, and 65% was needed.",
        "It has been waiting since 14:05.",
        # `statements` does not know these, and D-15 trusts them.
        "It has been waiting since 2026-06-02.",
        f"A second opinion is needed over {EURO}500.",
        f"This is {CASE_ID}.",
        f"This is {CASE_ID} in {RUN_ID}.",
    ],
)
def test_a_value_that_was_shown_may_be_in_an_answer(
    questions: ModuleType,
    prompt: Any,  # noqa: ANN401
    text: str,
) -> None:
    assert problem(questions, prompt, text, "answer", "status") is None


WRONG = {
    "euros of the question": f"Yes, {EURO}999.",
    "dollars of the question": "It cost $0.75.",
    "percentage of the question": "The check gave 97.5%.",
    "time of the question": "It came at 23:59.",
    "person of the question": "PERSON_9 called.",
    "euros of an earlier pair": f"It was {EURO}555.",
    "dollars of an earlier pair": "It cost $0.55.",
    "euros of System 2": f"The airline owes {EURO}777.",
    "dollars of System 2": "It cost $0.61.",
    "percentage of System 2": "It is 61%.",
    "time of System 2": "It came at 07:07.",
    "date of System 2": "It came on 3 July 2026.",
}
NOWHERE = {
    "euros": f"It was {EURO}998.",
    "dollars": "It cost $0.76.",
    "percentage": "The check gave 88%.",
    "wrong rounding": "The check gave 98%.",
    "time": "It came at 15:41.",
    "date": "It came on 9 August 2026.",
    "person": "PERSON_12 called.",
    "record": "See refund-1a2b3c4d.",
    "part of an ID": "See case-07e5ff1.",
    "part of an amount": "It cost $0.01.",
}


@pytest.mark.parametrize("text", [*WRONG.values(), *NOWHERE.values()], ids=[*WRONG, *NOWHERE])
@pytest.mark.parametrize("kind", ["answer", "no_advice", "off_topic"])
def test_a_value_that_was_not_shown_is_refused(
    questions: ModuleType,
    prompt: Any,  # noqa: ANN401
    text: str,
    kind: str,
) -> None:
    """What only the question, an earlier pair or a text of System 2 has, was not shown."""
    assert problem(questions, prompt, text, kind, "status") is not None


@pytest.mark.parametrize("text", [f"No record shows {EURO}999.", *WRONG.values()])
def test_a_text_that_nothing_shows_it_may_repeat_the_value(
    questions: ModuleType,
    prompt: Any,  # noqa: ANN401
    text: str,
) -> None:
    assert problem(questions, prompt, text, "not_in_records") is None


@pytest.mark.parametrize("text", NOWHERE.values(), ids=NOWHERE)
def test_a_value_that_stands_nowhere_is_refused_there_too(
    questions: ModuleType,
    prompt: Any,  # noqa: ANN401
    text: str,
) -> None:
    assert problem(questions, prompt, text, "not_in_records") is not None


def test_dollars_percentages_and_times_of_a_note_were_shown(
    questions: ModuleType,
    prompt: Any,  # noqa: ANN401
) -> None:
    """Notes are data that nobody has to follow, but what stands in them stands there."""
    text = "The note speaks of $12.50, 15% and 09:30."
    assert problem(questions, prompt, text, "answer", "note-1-one") is not None
    (first, *rest) = prompt.case.notes
    said = first.model_copy(update={"text": "I was told $12.50, or 15%, at 09:30."})
    case = prompt.case.model_copy(update={"notes": (said, *rest)})
    notes = [{"id": note.id, "text": note.text} for note in case.notes]
    changed = questions.QuestionPrompt(
        case=case, trusted=prompt.trusted, untrusted=prompt.untrusted | {"untrusted_notes": notes}
    )

    assert problem(questions, changed, text, "answer", "note-1-one") is None


# What the model gets (D-4, D-16)


def test_the_prompt_is_rules_and_data(questions: ModuleType, prompt: Any) -> None:  # noqa: ANN401
    system, user = questions.messages(prompt)

    assert (system["role"], user["role"]) == ("system", "user")
    assert json.loads(user["content"]) == json.loads(
        json.dumps(prompt.trusted | prompt.untrusted, default=str)
    )
    assert "reference text" in system["content"].lower()
    assert "untrusted_" in system["content"]
    for data in ("PERSON_2", "payment-one", CASE_ID, "777", "999"):
        assert data not in system["content"]


def test_the_same_prompt_gives_the_same_request(questions: ModuleType, prompt: Any) -> None:  # noqa: ANN401
    """A saved answer is found again only by the same request (D-17)."""
    assert json.dumps(questions.messages(prompt)) == json.dumps(questions.messages(prompt))
