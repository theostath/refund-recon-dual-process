"""Q2: a question and saved texts are reduced together with the case (D-11)."""

from collections.abc import Mapping, Sequence

import pytest
from p1_support import Script, make_case

from recon import privacy
from recon.privacy import DetectorFailed, Reduced, reduce_case, restore

PHONE = "6912345678"
PEOPLE = Script("Jonas Petrakis Maria Lind Anna")


def further(
    detector: Script,
    notes: Sequence[str],
    texts: Sequence[str],
    saved: Sequence[Mapping[str, str]] = (),
) -> tuple[list[str], list[str], dict[str, str]]:
    """The notes and the further texts after the reduction, and the names."""
    found = privacy.reduce_texts(make_case(*notes), list(texts), detector, saved=saved)
    return [note.text for note in found.case.notes], list(found.further), dict(found.names)


def test_a_name_in_the_question_gets_the_placeholder_of_the_notes() -> None:
    notes, texts, names = further(
        PEOPLE, ["Maria Lind rang.", "Jonas paid."], ["Did Jonas pay Anna?"]
    )

    assert notes == ["PERSON_1 rang.", "PERSON_2 paid."]
    assert texts == ["Did PERSON_2 pay PERSON_3?"]
    assert names == {"PERSON_1": "Maria Lind", "PERSON_2": "Jonas", "PERSON_3": "Anna"}


def test_a_full_name_in_the_question_joins_its_parts_and_keeps_the_others_apart() -> None:
    """The review's example. Before the question, `PERSON_2` was Petrakis and `PERSON_3` Maria."""
    case = make_case("Jonas rang.", "Petrakis paid.", "Maria waits.")
    before = reduce_case(case, PEOPLE)
    assert before.names == {"PERSON_1": "Jonas", "PERSON_2": "Petrakis", "PERSON_3": "Maria"}
    saved = "PERSON_3 waits for PERSON_2."

    found = privacy.reduce_texts(
        case,
        [restore(saved, before.names), "Is Jonas Petrakis right?"],
        PEOPLE,
        saved=[before.names],
    )

    assert [note.text for note in found.case.notes] == [
        "PERSON_1 rang.",
        "PERSON_1 paid.",
        "PERSON_2 waits.",
    ]
    assert list(found.further) == ["PERSON_2 waits for PERSON_1.", "Is PERSON_1 right?"]
    assert found.names == {"PERSON_1": "Jonas Petrakis", "PERSON_2": "Maria"}


def test_further_texts_are_numbered_after_the_case_and_in_their_order() -> None:
    case = make_case("Maria rang.", references={"booking-508837bd": "For Jonas."})

    found = privacy.reduce_texts(case, ["Anna?", "Lind?"], PEOPLE)

    assert found.names == {
        "PERSON_1": "Maria",
        "PERSON_2": "Jonas",
        "PERSON_3": "Anna",
        "PERSON_4": "Lind",
    }
    assert list(found.further) == ["PERSON_3?", "PERSON_4?"]


def test_a_restored_phone_goes_out_without_its_cue_word_and_its_number() -> None:
    """Ten digits alone are no phone, so a fresh look at the restored text would miss it."""
    case = make_case(f"Jonas says: call {PHONE}.")
    before = reduce_case(case, PEOPLE)
    assert before.names == {"PERSON_1": "Jonas", "PHONE_1": PHONE}
    explanation = "PERSON_1 can be reached at PHONE_1."
    restored = restore(explanation, before.names)
    assert restored == f"Jonas can be reached at {PHONE}."

    found = privacy.reduce_texts(case, [restored], PEOPLE, saved=[before.names])

    assert list(found.further) == [explanation]
    assert found.names == before.names


@pytest.mark.parametrize("written", [PHONE, "691 234 5678", "691-234-5678"])
def test_a_phone_of_the_notes_is_found_in_the_question_as_it_is(written: str) -> None:
    _, texts, names = further(
        PEOPLE, [f"Please call {PHONE}."], [f"Is {written} the right number?"]
    )

    assert texts == ["Is PHONE_1 the right number?"]
    assert names == {"PHONE_1": PHONE}


def test_a_phone_that_only_one_further_text_shows_is_replaced_in_all_of_them() -> None:
    _, texts, _ = further(PEOPLE, ["Nothing."], [f"Is it {PHONE}?", f"I had to call {PHONE}."])

    assert texts == ["Is it PHONE_1?", "I had to call PHONE_1."]


def test_a_phone_that_only_the_saved_names_have_is_replaced() -> None:
    """The text that made it a phone, an earlier question, need not go along any more."""
    _, texts, names = further(PEOPLE, ["Nothing."], [f"Is it {PHONE}?"], saved=[{"PHONE_4": PHONE}])

    assert texts == ["Is it PHONE_1?"]
    assert names == {"PHONE_1": PHONE}


def test_a_saved_phone_does_not_take_the_number_of_another() -> None:
    notes, texts, names = further(
        PEOPLE, ["Please call 6900000001."], [f"Is it {PHONE}?"], saved=[{"PHONE_1": PHONE}]
    )

    assert notes == ["Please call PHONE_1."]
    assert texts == ["Is it PHONE_2?"]
    assert names == {"PHONE_1": "6900000001", "PHONE_2": PHONE}


def test_a_person_of_the_saved_names_is_not_looked_for() -> None:
    """Only the four kinds that code finds by their form. The detector sees every text itself."""
    _, texts, names = further(Script(), ["Nothing."], ["Is Anna here?"], [{"PERSON_1": "Anna"}])

    assert texts == ["Is Anna here?"]
    assert names == {}


def test_every_kind_of_the_question_is_replaced() -> None:
    _, texts, names = further(
        PEOPLE,
        ["Nothing."],
        ["Is it anna@example.com, 4111 1111 1111 1111 or GB29 NWBK 6016 1331 9268 19?"],
    )

    assert texts == ["Is it EMAIL_1, CARD_1 or IBAN_1?"]
    assert set(names) == {"EMAIL_1", "CARD_1", "IBAN_1"}


def test_without_further_texts_the_result_is_as_before() -> None:
    case = make_case(
        f"Jonas Petrakis rang. Call {PHONE}.",
        "Petrakis wrote to anna@example.com.",
        references={"booking-508837bd": "For Maria Lind."},
    )
    before = reduce_case(case, PEOPLE)

    found = privacy.reduce_texts(case, (), PEOPLE)

    assert isinstance(before, Reduced)
    assert (found.case, dict(found.names)) == (before.case, dict(before.names))
    assert tuple(found.further) == ()


def test_a_question_without_a_name_changes_nothing_in_the_case() -> None:
    case = make_case(f"Jonas Petrakis rang. Call {PHONE}.")

    found = privacy.reduce_texts(case, ["Why is 1234567890 open?"], PEOPLE)

    assert found.case == reduce_case(case, PEOPLE).case
    assert list(found.further) == ["Why is 1234567890 open?"]


def test_a_detector_that_fails_at_the_question_gives_an_error_without_it() -> None:
    def detect(text: str) -> list[privacy.Token]:
        """Fail at the question only."""
        if "Anna" in text:
            raise ValueError(f"cannot read {text}")
        return PEOPLE(text)

    with pytest.raises(DetectorFailed) as caught:
        privacy.reduce_texts(make_case("Jonas rang."), ["Is Anna here?"], detect)

    assert "Anna" not in str(caught.value)
    assert caught.value.__cause__ is None
