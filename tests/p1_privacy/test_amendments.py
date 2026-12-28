"""A-1 to A-4 of the spec: months as first names, ignorable characters, apostrophes, ten digits."""

# ruff: noqa: RUF001 - curly apostrophes and Greek letters are what these tests are about

import pytest
from p1_support import (
    CASE,
    NOBODY,
    Script,
    cleaned,
    make_case,
    reduced_text,
    reduced_texts,
    texts_of,
)

from recon.privacy import Detector, reduce_case

_MONTHS_TEXT = """
    January February March April May June July August September October November December
"""
MONTHS = _MONTHS_TEXT.split()

# A-1


@pytest.mark.parametrize("month", MONTHS)
def test_a_month_marked_as_part_of_a_person_before_a_name_belongs_to_it(month: str) -> None:
    texts, names = reduced_texts(
        Script(f"{month} Okoro"), f"{month} Okoro paid. Okoro rang, then {month} Okoro's bank."
    )
    assert texts == ["PERSON_1 paid. PERSON_1 rang, then PERSON_1's bank."]
    assert names == {"PERSON_1": f"{month} Okoro"}


def test_a_month_between_two_name_words_belongs_to_the_name() -> None:
    texts, names = reduced_texts(Script("Linnea May Farrow"), "Linnea May Farrow paid.")
    assert texts == ["PERSON_1 paid."]
    assert names == {"PERSON_1": "Linnea May Farrow"}


@pytest.mark.parametrize("proper", ["", "May Okoro"])
def test_a_month_that_is_not_marked_as_a_person_stays_before_a_name(proper: str) -> None:
    text = "The refund of in May Okoro paid."
    expected = "The refund of in May PERSON_1 paid."
    assert reduced_text(Script("Okoro", proper=proper), text) == expected


@pytest.mark.parametrize(
    "text",
    ["May rang.", "Paid in May.", "May, then June.", "May. Kirsten rang.", "May and Kirsten rang."],
)
def test_a_month_alone_stays_even_when_it_is_marked(text: str) -> None:
    detector = Script("May June Kirsten", proper="May June")
    assert reduced_text(detector, text) == text.replace("Kirsten", "PERSON_1")


def test_a_month_that_is_a_first_name_does_not_spread() -> None:
    texts, names = reduced_texts(
        Script("May Okoro", blind=["Missed"]),
        "May Okoro paid in May. May rang.",
        "Missed: in May, on 18 May 2026, may, MAY and okoro.",
    )
    assert texts == [
        "PERSON_1 paid in May. May rang.",
        "Missed: in May, on 18 May 2026, may, MAY and PERSON_1.",
    ]
    assert names == {"PERSON_1": "May Okoro"}


def test_another_fixed_word_before_a_name_still_stays() -> None:
    detector = Script("Friend Sunday Okoro", proper="Friend Sunday")
    assert reduced_text(detector, "Friend Okoro, Sunday Okoro") == (
        "Friend PERSON_1, Sunday PERSON_1"
    )


# A-2

IGNORABLE = {
    "combining grapheme joiner": "\u034f",
    "hangul choseong filler": "\u115f",
    "hangul jungseong filler": "\u1160",
    "hangul filler": "\u3164",
    "halfwidth hangul filler": "\uffa0",
    "khmer inherent vowel": "\u17b4",
    "mongolian selector one": "\u180b",
    "mongolian selector three": "\u180d",
    "mongolian vowel separator": "\u180e",
    "mongolian selector four": "\u180f",
    "variation selector 1": "\ufe00",
    "variation selector 16": "\ufe0f",
    "variation selector 17": "\U000e0100",
    "variation selector 256": "\U000e01ef",
}


@pytest.mark.parametrize("hidden", IGNORABLE.values(), ids=IGNORABLE.keys())
def test_an_ignorable_character_does_not_split_a_name_or_a_card(hidden: str) -> None:
    secret = f"{hidden.join('Anton')} paid by {hidden.join('4111 1111 1111 1111')}{hidden}."
    references = {i: secret for i in texts_of(CASE)}
    detector = Script("Anton")
    result = reduce_case(make_case(secret, references=references), detector)
    assert set(texts_of(result.case).values()) == {"PERSON_1 paid by CARD_1."}
    assert result.names == {"PERSON_1": "Anton", "CARD_1": "4111 1111 1111 1111"}
    assert {t for t in detector.calls if t} == {"Anton paid by 4111 1111 1111 1111."}


@pytest.mark.parametrize("hidden", IGNORABLE.values(), ids=IGNORABLE.keys())
def test_an_ignorable_character_does_not_hide_a_look_alike(hidden: str) -> None:
    assert reduced_text(NOBODY, f"to {hidden.join('PERSON_1')}") == "to [placeholder]"


def test_an_ignorable_character_does_not_keep_an_accent_from_its_letter() -> None:
    texts, names = reduced_texts(Script("José"), "Jose\u034f\u0301 paid.")
    assert texts == ["PERSON_1 paid."]
    assert names == {"PERSON_1": "José"}


@pytest.mark.parametrize(
    "text",
    [
        "Café, naïve, Zürich, Ångström, señor, Łódź",
        "Η πτήση ακυρώθηκε, ευχαριστώ",
        "Thanks 👍🏽 🙂 ❤ ✈ 🇬🇷",
        "x\u0323\u0304 has marks that do not join",
    ],
)
def test_accents_greek_and_emoji_stay_whole(text: str) -> None:
    assert reduced_texts(NOBODY, text) == ([text], {})


def test_an_emoji_loses_its_selector_only() -> None:
    assert reduced_text(NOBODY, "Thanks ❤\ufe0f a lot") == "Thanks ❤ a lot"


# A-3


def test_the_detector_gets_straight_apostrophes_and_the_text_keeps_its_own() -> None:
    detector = Script("Ana D'Angelo Nils")
    note = "It’s Ana D’Angelo’s, isn't it? Nils’ form, ‘quoted’ too."
    reference = "D’Angelo’s card"
    case = make_case(note, references={"payment-08800639": reference})
    result = reduce_case(case, detector)

    assert {t for t in detector.calls if t} == {t.replace("’", "'") for t in (note, reference)}
    assert texts_of(result.case)["note-00000001"] == (
        "It’s PERSON_1’s, isn't it? PERSON_2’ form, ‘quoted’ too."
    )
    assert result.case.payment.reference_text == "PERSON_1’s card"
    assert result.names == {"PERSON_1": "Ana D’Angelo", "PERSON_2": "Nils"}


def test_a_name_with_either_apostrophe_is_one_person() -> None:
    texts, names = reduced_texts(Script("D'Angelo"), "D’Angelo paid.", "D'Angelo rang.")
    assert texts == ["PERSON_1 paid.", "PERSON_1 rang."]
    assert names == {"PERSON_1": "D’Angelo"}


def test_the_real_detector_finds_a_name_with_a_curly_apostrophe(real_detector: Detector) -> None:
    result = reduce_case(make_case("O'Brien-Smith and D’Angelo flew."), real_detector)
    assert result.case.notes[0].text == "PERSON_1 and PERSON_2 flew."


# A-4


@pytest.mark.parametrize(
    "words",
    [
        "phone",
        "tel",
        "telephone",
        "mobile",
        "cell",
        "call",
        "ring",
        "whatsapp",
        "Phone",
        "TEL",
        "WhatsApp",
        "Tel.",
        "Phone:",
        "tel.:",
        "call me",
        "ring us",
        "whatsapp me at",
        "Call me on",
        "call us: ",
        "mobile on",
    ],
)
@pytest.mark.parametrize(
    "number", ["2101234567", "210 123 4567", "210-123-4567", "69 1234 5678", "6912 345 678"]
)
def test_ten_digits_after_a_word_for_a_phone_are_a_phone(words: str, number: str) -> None:
    texts, names = reduced_texts(NOBODY, f"Please {words} {number}, thanks.")
    assert texts == [f"Please {words} PHONE_1, thanks."]
    assert names == {"PHONE_1": number}


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("mobile:6912345678", "mobile:PHONE_1"),
        ("mobile 6912345678 2 refunds", "mobile PHONE_1 2 refunds"),
        ("call 6912345678.", "call PHONE_1."),
        ("call 3782 822463 10005", "call CARD_1"),  # begins with ten digits in two groups
        ("call me on +30 210 123 4567", "call me on PHONE_1"),
    ],
)
def test_a_number_after_such_a_word_ends_where_it_should(text: str, expected: str) -> None:
    assert reduced_text(NOBODY, text) == expected


def test_a_phone_after_such_a_word_is_found_in_a_reference_text() -> None:
    case = make_case(references={"booking-508837bd": "Mobile 6912345678"})
    result = reduce_case(case, NOBODY)
    assert texts_of(result.case)["booking-508837bd"] == "Mobile PHONE_1"


@pytest.mark.parametrize(
    "text",
    [
        "ticket 2345678901",
        "ticket 234 567 8901",
        "2345678901",
        "call about 2345678901",
        "call me about ticket 2345678901",
        "Recall 2345678901, spring 2345678901, cancel 2345678901",
        "The call. Ticket 2345678901",
        "ring 14 days later",
        "call 2 days before 2026-05-10",
        # Dates and times
        "call 2026-05-10",
        "call on 2026-05-10 14:30",
        "ring us on 10-05-2026 14:30",
        "call at 14:30 on 10/05/2026",
        "call 2026-05-10 2026-05-12",
        "call on 2026-05-10 14 people",
        # Amounts
        "call €1,234.56",
        "call me: €705.10 is missing",
        "call 1 234 567.89 €",
        "ring us at 1,234,567.89",
        # Not ten digits
        "call 210123456",
        "call 21012345678",
        "call 2202345678901",
        "call 220-2345678901",
        # IDs
        "call payment-08800639 2 days later",
    ],
)
def test_other_numbers_stay_with_and_without_such_a_word(text: str) -> None:
    assert reduced_texts(NOBODY, text) == ([cleaned(text)], {})
