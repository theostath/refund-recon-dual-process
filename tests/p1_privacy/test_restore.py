"""D-9: `restore` puts the names back by whole token."""

import pytest
from p1_support import Script, cleaned, make_case, reduced_texts, texts_of

from recon.privacy import reduce_case, restore

NAMES = {f"PERSON_{n}": f"Name{n}" for n in range(1, 13)} | {"EMAIL_1": "a@example.com"}


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("PERSON_1 paid PERSON_12.", "Name1 paid Name12."),
        ("PERSON_12 paid PERSON_1.", "Name12 paid Name1."),
        ("PERSON_1's mail is EMAIL_1.", "Name1's mail is a@example.com."),
        ("(PERSON_2),PERSON_3/PERSON_4", "(Name2),Name3/Name4"),
        ("**PERSON_1** and _PERSON_2_", "**Name1** and _Name2_"),
        ("PERSON_1\nPERSON_1", "Name1\nName1"),
        # No entry
        ("PERSON_13 and PERSON_123", "PERSON_13 and PERSON_123"),
        ("EMAIL_2, CARD_1, [placeholder]", "EMAIL_2, CARD_1, [placeholder]"),
        # No whole token
        ("SALESPERSON_1 and PERSON_1st", "SALESPERSON_1 and PERSON_1st"),
        ("", ""),
    ],
)
def test_whole_placeholders_with_an_entry_are_restored(text: str, expected: str) -> None:
    assert restore(text, NAMES) == expected


def test_a_text_without_any_entry_stays() -> None:
    assert restore("PERSON_1 paid", {}) == "PERSON_1 paid"


def test_a_value_that_looks_like_a_placeholder_is_not_replaced_again() -> None:
    names = {"PERSON_1": "PERSON_2", "PERSON_2": "PERSON_1", "PERSON_3": "x PERSON_1 y"}
    text = "PERSON_1, PERSON_2, PERSON_3"
    assert restore(text, names) == "PERSON_2, PERSON_1, x PERSON_1 y"


def test_a_value_is_put_back_as_it_is() -> None:
    value = r"\1 \g<0> $1 {0} \n %s"
    assert restore("by PERSON_1.", {"PERSON_1": value}) == f"by {value}."


def test_the_names_are_not_changed() -> None:
    names = dict(NAMES)
    restore("PERSON_1 and PERSON_99", names)
    assert names == NAMES


def test_a_round_trip_gives_the_cleaned_texts_back() -> None:
    notes = [
        "Anton Sellerby's mail is anton@example.com, he said to Kirsten.",
        "Kirsten and Anton Sellerby: +30 210 123 4567, 4111 1111 1111 1111.",
        "GB82 WEST 1234 5698 7654 32 is Al\u200bdo O'Brien-Smith's.",
    ]
    references = {"booking-2c59cd3a": "For Kirsten and Aldo O'Brien-Smith."}
    case = make_case(*notes, references=references)
    result = reduce_case(case, Script("Anton Sellerby Kirsten Aldo O'Brien Smith"))
    before = {i: cleaned(text) for i, text in texts_of(case).items()}
    after = texts_of(result.case)
    assert after != before
    assert {i: restore(text, result.names) for i, text in after.items()} == before


def test_a_short_form_comes_back_as_the_fullest_form() -> None:
    detector = Script("Jonas Petrakis J")
    texts, names = reduced_texts(detector, "J. Petrakis rang.", "Jonas Petrakis paid, Jonas said.")
    assert [restore(text, names) for text in texts] == [
        "Jonas Petrakis rang.",
        "Jonas Petrakis paid, Jonas Petrakis said.",
    ]
