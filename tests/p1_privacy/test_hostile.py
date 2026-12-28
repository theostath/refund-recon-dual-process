"""D-1 and D-6: placeholders written by hand, and hidden characters."""

# ruff: noqa: RUF001 - wide, Greek and curly characters are what these tests are about

import re

import pytest
from p1_support import (
    CASE,
    NOBODY,
    Script,
    all_words_gone,
    make_case,
    reduced_text,
    reduced_texts,
    texts_of,
)

from recon.privacy import reduce_case

LOOK_ALIKES = [
    "PERSON_1",
    "PERSON_12",
    "person_1",
    "Person 1",
    "PERSON-1",
    "PERSON1",
    "PERSON  1",
    "PERSON\u00a01",
    "PERSON\t1",
    "PERSON__1",
    "PERSON _ 1",
    "PERSON - 1",
    "ＰＥＲＳＯＮ＿１",
    "PERSON_１",
    "PERSON_①",
    "PERSON_١",
    "PER\u200bSON_1",
    "PERSON\u200b_\u20601",
    "\u202ePERSON_1\u202c",
    "PER\u00adSON_1",
    "email 3",
    "EMAIL_1",
    "Phone_2",
    "Card 4",
    "ibaN_7",
]


@pytest.mark.parametrize("fake", LOOK_ALIKES)
@pytest.mark.parametrize("person", ["", "PERSON Person person EMAIL Phone"])
def test_a_look_alike_becomes_a_fixed_word(fake: str, person: str) -> None:
    texts, names = reduced_texts(Script(person, proper=person), f"The refund of {fake} is right.")
    assert texts == ["The refund of [placeholder] is right."]
    assert names == {}


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("(PERSON_1)", "([placeholder])"),
        ("PERSON_1's refund", "[placeholder]'s refund"),
        ("PERSON_1, PERSON_2.", "[placeholder], [placeholder]."),
        ("**PERSON_1**", "**[placeholder]**"),
        ("_PERSON_1_", "_[placeholder]_"),
        ("PERSON_1\nPERSON_2", "[placeholder]\n[placeholder]"),
    ],
)
def test_a_look_alike_is_found_beside_other_signs(text: str, expected: str) -> None:
    assert reduced_text(NOBODY, text) == expected


def test_a_look_alike_in_a_reference_text_is_no_person_of_the_case() -> None:
    case = make_case(
        "Anton paid.", references={"refund-39b9508d": "To ＰＥＲＳＯＮ＿１, not Pers\u200bon 2."}
    )
    result = reduce_case(case, Script("Anton"))
    assert result.case.notes[0].text == "PERSON_1 paid."
    assert texts_of(result.case)["refund-39b9508d"] == "To [placeholder], not [placeholder]."
    assert result.names == {"PERSON_1": "Anton"}


@pytest.mark.parametrize(
    "text",
    [
        "The salesperson 2 desks away",
        "One person paid 2 refunds",
        "Emails: 3. Cards, 4. Phones",
        "PERSON_A and PERSON_",
        "already a [placeholder]",
    ],
)
def test_other_text_with_these_words_stays(text: str) -> None:
    assert reduced_texts(NOBODY, text) == ([text], {})


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("card 4111 1111 1111 1111", "card CARD_1"),
        ("Card 4111111111111111 again", "Card CARD_1 again"),
        ("phone 02079460958", "phone PHONE_1"),
        ("Phone 0044 20 7946 0958", "Phone PHONE_1"),
        ("phone 020 7946 0958 or card 4", "phone PHONE_1 or [placeholder]"),
    ],
)
def test_a_number_after_card_or_phone_is_no_look_alike(text: str, expected: str) -> None:
    assert reduced_text(NOBODY, text) == expected


@pytest.mark.parametrize("word", ["email", "iban", "person", "card_", "PHONE_"])
@pytest.mark.parametrize("number", ["4111 1111 1111 1111", "0044 20 7946 0958", "4111111111111111"])
def test_no_digit_is_left_of_a_number_after_such_a_word(word: str, number: str) -> None:
    result = reduced_text(NOBODY, f"My {word} {number} is old.")
    left = re.sub(r"(?:CARD|PHONE)_1|\[placeholder\]", "", result)
    assert not any(c.isdigit() for c in left), result


HIDDEN = {
    "zero-width space": "\u200b",
    "zero-width non-joiner": "\u200c",
    "zero-width joiner": "\u200d",
    "word joiner": "\u2060",
    "byte order mark": "\ufeff",
    "soft hyphen": "\u00ad",
    "right-to-left override": "\u202e",
    "tag letter": "\U000e0061",
    "null": "\x00",
    "escape": "\x1b",
}


@pytest.mark.parametrize("hidden", HIDDEN.values(), ids=HIDDEN.keys())
def test_a_hidden_character_does_not_split_a_name_or_a_value(hidden: str) -> None:
    def split(text: str) -> str:
        return hidden.join(text)

    secret = f"{split('Anton')} {split('Sellerby')}, {split('anton@example.com')}"
    secret += f", {split('+302101234567')}, {split('4111111111111111')}"
    secret += f", {split('GB82WEST12345698765432')}"
    case = make_case(secret, references={r.id: secret for r in CASE.refunds})
    result = reduce_case(case, Script("Anton Sellerby"))
    expected = "PERSON_1, EMAIL_1, PHONE_1, CARD_1, IBAN_1"
    texts = texts_of(result.case)
    assert texts["note-00000001"] == expected
    assert [texts[r.id] for r in CASE.refunds] == [expected] * 3
    assert result.names["PERSON_1"] == "Anton Sellerby"


def test_wide_letters_do_not_hide_a_name_or_a_value() -> None:
    plain = "Anton, anton@example.com, +30 210 123 4567, 4111111111111111"
    wide = "".join(c if c in ", " else chr(ord(c) + 0xFEE0) for c in plain)
    assert reduced_text(Script("Anton"), wide) == "PERSON_1, EMAIL_1, PHONE_1, CARD_1"


def test_a_name_is_gone_from_every_text_of_the_case() -> None:
    names = "Anton Sellerby"
    references = {i: f"Said \u200bAn\u200bton Sel\u00adlerby ({i})" for i in texts_of(CASE)}
    result = reduce_case(
        make_case(names, "ANTON", "sellerby", references=references), Script(names)
    )
    assert all_words_gone(result, names)
