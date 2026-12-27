"""Names, defaults and texts that the pipeline settles, without a worker (D-1, D-9, D-10, D-11)."""

import json
from typing import Any

import pytest
import sqlalchemy as sa
from p2_cases import make_case
from p2_support import World

from recon import store
from recon.config import Limits, RunSnapshot, Settings
from recon.domain import Handoff, Note, Proposal, RecordExists
from recon.facts import RefundCase, compute_facts
from recon.guardrails import run_tool
from recon.models import Call
from recon.system2 import next_step, perform, start

# The snapshot


def test_every_new_run_is_reduced(monkeypatch: pytest.MonkeyPatch) -> None:
    """No setting of the environment turns it off."""
    for name in ("REDUCE_PERSONAL_DATA", "RECON_REDUCE_PERSONAL_DATA"):
        monkeypatch.setenv(name, "false")

    assert Settings().snapshot().reduce_personal_data is True


def test_an_old_snapshot_loads_and_means_off() -> None:
    old = json.loads(Settings().snapshot().model_dump_json())
    del old["reduce_personal_data"]

    assert RunSnapshot.model_validate(old).reduce_personal_data is False
    assert RunSnapshot.model_validate_json(json.dumps(old)).reduce_personal_data is False


@pytest.mark.parametrize("split", ["test", None])
def test_no_other_evaluation_starts_without_the_reduction(world: World, split: str | None) -> None:
    snapshot = world.settings.snapshot().model_copy(update={"reduce_personal_data": False})

    with pytest.raises(ValueError, match="development"):
        world.evaluate("one", snapshot=snapshot, split=split)
    assert world.rows(store.runs) == []


# The table


def test_the_columns_of_the_table() -> None:
    table: sa.Table = store.reductions  # type: ignore[attr-defined]

    assert {column.name for column in table.columns} == {
        "run_id",
        "case_id",
        "reduced_case",
        "names",
        "created_at",
    }
    assert [column.name for column in table.primary_key] == ["run_id", "case_id"]


# System 2 takes the case as it is


def handoff(case: RefundCase) -> Handoff:
    """What System 1 gives to System 2 about a case."""
    return Handoff(
        case_id=case.id, facts=compute_facts(case), notes=case.notes, s1=None, reasons=()
    )


@pytest.mark.parametrize("text", ["PERSON_1 " * 1_000, "a\u200bb"], ids=["longer", "hidden"])
def test_system_2_does_not_check_the_input_again(text: str) -> None:
    """The original passed the check; placeholders may be longer than what they stand for."""
    case = make_case("one").model_copy(update={"notes": (Note(id="note-1-one", text=text),)})

    state = start(handoff(case), case, settings=Settings().snapshot())

    assert next_step(state) is not None


# The prompts (D-10, A-7)


class Prompts:
    """Keeps the first request of each system, and then stops."""

    def __init__(self) -> None:
        self.texts: list[str] = []

    def ask_system1(self, _call: Call, *, questions: Any, **_rest: Any) -> None:  # noqa: ANN401
        """Keep the questions."""
        self.texts.append(json.dumps({key: q.model_dump() for key, q in questions.items()}))
        raise StopIteration

    def ask_system2(self, _call: Call, *, messages: Any, **_rest: Any) -> None:  # noqa: ANN401
        """Keep the instructions."""
        self.texts.append(str(messages[0]["content"]))
        raise StopIteration


def call_for(purpose: str) -> Call:
    """A call of no real workflow."""
    return Call(
        workflow_id="w",
        settings=Settings().snapshot(),
        purpose=purpose,
        run_id="r",
        case_id="case-one",
    )


def prompt_of_system1() -> str:
    """The questions about a case, without the case."""
    from recon.system1 import assess

    case, models = make_case("one"), Prompts()
    with pytest.raises(StopIteration):
        assess(models, call_for("system1"), case=case, facts=compute_facts(case))  # type: ignore[arg-type]
    return models.texts[0]


def prompt_of_the_check() -> str:
    """The questions about a proposal, without the case."""
    from recon.check import check_proposal

    case, models = make_case("one"), Prompts()
    facts = compute_facts(case)
    proposal = Proposal(
        candidate_id=facts.candidates[0].id,
        claims=(RecordExists(record_id="payment-one"),),
        explanation="",
    )
    with pytest.raises(StopIteration):
        check_proposal(models, call_for("check"), case=case, facts=facts, proposal=proposal)  # type: ignore[arg-type]
    return models.texts[0]


def prompt_of_system2() -> str:
    """The instructions of a conversation, without the case."""
    case, models = make_case("one"), Prompts()
    state = start(handoff(case), case, settings=Settings().snapshot())
    with pytest.raises(StopIteration):
        perform(models, call_for("system2"), state, case=case)  # type: ignore[arg-type]
    return models.texts[0]


@pytest.mark.parametrize("prompt", [prompt_of_system1, prompt_of_the_check, prompt_of_system2])
def test_the_prompts_say_what_a_placeholder_is(prompt: Any) -> None:  # noqa: ANN401
    text = " ".join(prompt().split()).casefold()

    assert "placeholder" in text
    for kind in ("person_1", "email_1", "phone_1", "card_1", "iban_1"):
        assert kind in text
    for word in ("no evidence", "place", "company"):
        assert word in text


# A text that a tool cuts


@pytest.mark.parametrize("kind", ["PERSON", "EMAIL", "PHONE", "CARD", "IBAN"])
@pytest.mark.parametrize("missing", [1, 2, 3])
def test_a_cut_never_makes_another_placeholder(kind: str, missing: int) -> None:
    """`PERSON_1` would be somebody else than the `PERSON_123` that was cut."""
    text = f"Agreed with {kind}_123"
    case = make_case("one")
    booking = case.booking.model_copy(update={"reference_text": f"{text} by phone"})
    case = case.model_copy(update={"booking": booking})
    limits = Limits(tool_result_chars=len(text) - missing)

    found = run_tool(case, "get_record", '{"record_id": "booking-one"}', limits=limits)

    assert (found.reference_text, found.cut) == ("Agreed with ", True)


def test_a_cut_after_a_whole_placeholder_keeps_it() -> None:
    text = "Agreed with PERSON_12"
    case = make_case("one")
    booking = case.booking.model_copy(update={"reference_text": f"{text} by phone"})
    case = case.model_copy(update={"booking": booking})
    limits = Limits(tool_result_chars=len(text))

    found = run_tool(case, "get_record", '{"record_id": "booking-one"}', limits=limits)

    assert (found.reference_text, found.cut) == (text, True)
