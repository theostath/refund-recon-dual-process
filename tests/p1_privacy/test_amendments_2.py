"""A-8 to A-14 of the spec: airline names, digits, separators, more cards, spreading, particles."""

# ruff: noqa: RUF001 - unusual dashes are what some of these tests are about

from collections.abc import Callable
from typing import Any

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

from recon.privacy import Detector, DetectorFailed, Token, reduce_case, restore

# A-8


@pytest.mark.parametrize("title", ["MR", "MRS", "MS", "MISS", "MSTR", "CHD", "INF"])
@pytest.mark.parametrize("space", [" ", ""])
def test_an_airline_name_with_a_title_is_a_name(title: str, space: str) -> None:
    texts, names = reduced_texts(NOBODY, f"PAX SELLERBY/ANTON{space}{title} PAID")
    assert texts == [f"PAX PERSON_1 {title} PAID"]
    assert names == {"PERSON_1": "SELLERBY/ANTON"}


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("1SELLERBY/ANTON MR", "1 PERSON_1 MR"),
        ("1SELLERBY/ANTONMR.", "1 PERSON_1 MR."),
        ("NM1HADDAD/SAMIR", "NM1 PERSON_1"),
        ("1HADDAD/SAMIR 2QUIST/SELMA", "1 PERSON_1 2 PERSON_2"),
        ("1LEE/KIM MS", "1 PERSON_1 MS"),
        ("(QUIST/SELMA MRS)", "(PERSON_1 MRS)"),
    ],
)
def test_the_digit_and_the_title_of_an_airline_name_stay(text: str, expected: str) -> None:
    assert reduced_text(NOBODY, text) == expected


@pytest.mark.parametrize("marks", ["", "SELLERBY", "ANTON", "SELLERBY ANTON MR"])
def test_an_airline_name_does_not_depend_on_the_detector(marks: str) -> None:
    detector = Script(marks, proper=marks)
    assert reduced_text(detector, "SELLERBY/ANTON MR, 1SELLERBY/ANTON") == (
        "PERSON_1 MR, 1 PERSON_1"
    )


def test_an_airline_name_is_the_same_person_in_every_other_form() -> None:
    texts, names = reduced_texts(
        Script("Anton Sellerby A", blind=["Missed"]),
        "Anton Sellerby rang, A. Sellerby too.",
        "1SELLERBY/ANTON MR",
        "Missed: Sellerby, anton and ANTON.",
    )
    assert texts == [
        "PERSON_1 rang, PERSON_1 too.",
        "1 PERSON_1 MR",
        "Missed: PERSON_1, PERSON_1 and PERSON_1.",
    ]
    assert names == {"PERSON_1": "Anton Sellerby"}


def test_an_airline_name_alone_spreads_to_lower_case_but_not_to_verbs() -> None:
    texts, _ = reduced_texts(
        Script(function="mark he will"), "1HADDAD/MARK MR", "told haddad no, he will mark it"
    )
    assert texts == ["1 PERSON_1 MR", "told PERSON_1 no, he will mark it"]


def test_two_airline_names_with_one_surname_are_two_people() -> None:
    texts, _ = reduced_texts(NOBODY, "1FARROW/LINNEA MRS 1FARROW/NILS MR", "Farrow paid")
    assert texts == ["1 PERSON_1 MRS 1 PERSON_2 MR", "PERSON_3 paid"]


@pytest.mark.parametrize(
    "text",
    [
        "ATH/LHR",
        "Route ATH/LHR/JFK, then LHR/ATH.",
        "2ATH/LHR 14 May",
        "BA0417 ATH/LHR 14MAY",
        "BA0417/BA0418",
        "refund and/or fee",
        "Ask him and/or Mr Quist",
        "REFUND AND/OR MR QUIST",
        "MR/MRS",
        "MR/MRS QUIST",
        "1MR/MRS",
        "1/2 of it, 3/4 paid, 24/7",
        "50EUR/NIGHT",
        "10EUR/PERSON",
        "14MAY/JUNE",
        "20kg/bag, 2bags/passenger",
        "Terms/claims, items/forms",
        "CARRIER/AGENT MR",
        "SELLERBY PAID/UNPAID",
        "https://example.org/a/b",
    ],
)
def test_other_text_with_a_slash_stays(text: str) -> None:
    assert reduced_texts(NOBODY, text) == ([text], {})


# A-9


def _split(text: str) -> list[Token]:
    """A detector that cuts between letters and digits, and marks PETRAKIS and Jonas."""
    tokens = []
    for name in ("PETRAKIS", "Jonas"):
        start = text.find(name)
        if start >= 0:
            tokens.append(Token(start, start + len(name), True, True, False))
    return tokens


@pytest.mark.parametrize("detector", [Script("PETRAKIS2"), _split], ids=["one token", "two"])
def test_a_marked_name_that_touches_a_digit_is_replaced(detector: Detector) -> None:
    result = reduce_case(make_case("PETRAKIS2 paid."), detector)
    # "PERSON_12" would be another person of the case.
    assert result.case.notes[0].text == "PERSON_1 2 paid."
    assert result.names == {"PERSON_1": "PETRAKIS"}


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("PETRAKIS2 and Petrakis14", "PERSON_1 2 and PERSON_1 14"),
        ("2PETRAKIS", "2 PERSON_1"),
        ("petrakis2", "PERSON_1 2"),
        ("JONAS PETRAKIS2", "PERSON_1 2"),
        ("PETRAKIS14MAY", "PERSON_1 14MAY"),
    ],
)
def test_a_known_name_that_touches_a_digit_is_replaced(text: str, expected: str) -> None:
    texts, names = reduced_texts(
        Script("Jonas Petrakis", blind=["Missed"]), "Jonas Petrakis paid.", f"Missed: {text}."
    )
    assert texts == ["PERSON_1 paid.", f"Missed: {expected}."]
    assert names == {"PERSON_1": "Jonas Petrakis"}


@pytest.mark.parametrize(
    "text",
    [
        "BA0417, OA312 and row 14C",
        "Ann2 and Bea14",  # fewer than four letters
        "REFUND2, Flight0417, TICKET2201234567890 and form2",
        "14MAY, MAY2026, 14MARCH and AUGUST14",
        "Will2 pay",
    ],
)
def test_other_words_with_digits_stay_even_when_they_are_marked(text: str) -> None:
    marks = "BA0417 OA312 14C REFUND2 Flight0417 TICKET2201234567890 form2 14MAY MAY2026"
    detector = Script(f"{marks} 14MARCH AUGUST14 Ann Bea")
    expected = ["PERSON_1 and PERSON_2 paid.", text]
    texts, _ = reduced_texts(detector, "Ann and Bea paid.", text)
    assert texts == expected


def test_a_code_that_is_only_a_proper_noun_stays() -> None:
    text = "Code XKCDQP2, order ORDRE0012345"
    assert reduced_text(Script(proper="XKCDQP2 ORDRE0012345"), text) == text


def test_ids_stay_beside_a_name_with_the_same_letters() -> None:
    payment = CASE.payment.model_copy(update={"id": "payment-dada2dad"})
    linked = CASE.booking.model_copy(update={"id": "booking-beef0123"})
    case = make_case("Beef and Dada paid.", "booking-beef0123, payment-dada2dad, dada2")
    case = case.model_copy(update={"payment": payment, "booking": linked})
    result = reduce_case(case, Script("Beef Dada"))
    assert [n.text for n in result.case.notes] == [
        "PERSON_1 and PERSON_2 paid.",
        "booking-beef0123, payment-dada2dad, PERSON_2 2",
    ]


# A-10


@pytest.mark.parametrize("phone", ["+30 697 555 0142", "0030 697 555 0142", "0210 555 0142"])
@pytest.mark.parametrize(
    "rest",
    [
        "91.50 EUR",
        "91,50 €",
        "120.00",
        "1,234.50 EUR",
        "91 EUR",
        "120 EUR",
        "€91",
        "EUR 91.50",
        "2026-05-10",
        "10/05/2026",
        "10.05.2026",
        "14 May",
        "14 May 2026",
        "2 refunds",
        "14 days",
        "2201234567890",
    ],
)
def test_a_phone_takes_nothing_of_what_follows_it(phone: str, rest: str) -> None:
    texts, names = reduced_texts(NOBODY, f"{phone} {rest}")
    assert texts == [f"PHONE_1 {rest}"]
    assert names == {"PHONE_1": phone}


def test_a_phone_after_its_word_takes_nothing_of_what_follows_it() -> None:
    text = "call 697 555 0142 91.50 EUR, mob 6975550142 14 May, ph 6975550142 2 refunds"
    assert reduced_text(NOBODY, text) == (
        "call PHONE_1 91.50 EUR, mob PHONE_1 14 May, ph PHONE_1 2 refunds"
    )


@pytest.mark.parametrize("phone", ["+33 6 12 34 56 78", "+30 697 123 45 67", "01 42 68 53 00"])
def test_a_phone_that_ends_in_pairs_is_replaced_whole(phone: str) -> None:
    assert reduced_text(NOBODY, f"Ring {phone} now") == "Ring PHONE_1 now"


# A-11

SEPARATORS = {
    "en dash": "–",
    "em dash": "—",
    "figure dash": "\u2012",
    "non-breaking hyphen": "\u2011",
    "horizontal bar": "\u2015",
    "minus": "\u2212",
    "wide hyphen": "\uff0d",
    "full stop": ".",
    "slash": "/",
    "two spaces": "  ",
    "four spaces": "    ",
    "no-break space": "\u00a0",
}


@pytest.mark.parametrize("separator", SEPARATORS.values(), ids=SEPARATORS.keys())
@pytest.mark.parametrize(
    ("before", "groups", "kind"),
    [
        ("", "+30 697 555 0142", "PHONE"),
        ("", "0030 697 555 0142", "PHONE"),
        ("", "0210 555 0142", "PHONE"),
        ("call ", "697 555 0142", "PHONE"),
        ("", "4111 1111 1111 1111", "CARD"),
        ("", "3782 822463 10005", "CARD"),
        ("", "GB82 WEST 1234 5698 7654 32", "IBAN"),
        ("", "DE89 3704 0044 0532 0130 00", "IBAN"),
    ],
)
def test_other_separators_hide_no_number(
    before: str, groups: str, kind: str, separator: str
) -> None:
    value = separator.join(groups.split())
    texts, _ = reduced_texts(NOBODY, f"{before}{groups}; {before}{value}.")
    assert texts == [f"{before}{kind}_1; {before}{kind}_1."]


@pytest.mark.parametrize("phone", ["+(30) 697 555 0142", "+(30)6975550142", "+(44) 20-7946-0958"])
def test_a_country_code_in_brackets_begins_a_phone(phone: str) -> None:
    texts, names = reduced_texts(NOBODY, f"Ring {phone} now")
    assert texts == ["Ring PHONE_1 now"]
    assert names == {"PHONE_1": phone}


def test_two_phones_with_a_slash_between_them_are_two() -> None:
    text = "0210 555 0142/0210 555 0143"
    assert reduced_text(NOBODY, text) == "PHONE_1/PHONE_2"


@pytest.mark.parametrize(
    "text",
    [
        # Dates and times
        "01/02/2026–05/02/2026",
        "01/02/2026-05/02/2026",
        "01.02.2026 – 05.02.2026",
        "2026-05-10/2026-05-12",
        "2026–05–10 2026–05–12",
        "01/02/26–05/02/26",
        "01.02.2026 14.30",
        "01.02.2026    05.02.2026",
        "09.30–10.45, 11.15–12.30",
        "09.30 10.45 11.15 12.30",
        "call 10.05.2026 14.30",
        "call 10/05/26 14 people",
        # Amounts
        "fees 0.50 0.75 0.80 0.95",
        "fees 0,50 / 0,75 / 0,80 / 0,95",
        "paid 40.00 50.00 60.00 70.03",  # the digits pass Luhn, as a card that begins with 4
        "paid 52.10 61.35 48.00 91.04",  # and with 52
        "1.234.567,89 €",
        "call 12 345 678.90 €",
        # Ticket, order and other numbers
        "ticket 220/2345678901",
        "ticket 220–2345678901",
        "ticket 220.2345678901",
        "tickets 2202345678901/02 and 2202345678902–03",
        "ticket 3902345678901 2 bags",  # 14 digits that pass Luhn, as a card of Diners
        "order 0012345/2026",
        "file 0417/2026, approval 0418",
        "seats 14/15/16, codes 14–52",
        "flight BA0417/0418",
    ],
)
def test_evidence_with_these_separators_stays(text: str) -> None:
    assert reduced_texts(NOBODY, text) == ([cleaned(text)], {})


@pytest.mark.parametrize("separator", ["–", ".", "/", " "])
def test_ids_stay_beside_these_separators(separator: str) -> None:
    text = separator.join(["payment-08800639", "chargeback-00442079", "case-00288b24"])
    assert reduced_texts(NOBODY, text) == ([text], {})


# A-12


@pytest.mark.parametrize(
    "card",
    [
        "30048071935269",
        "3054 807193 5268",
        "38480719352643",
        "3948 071935 2642",
        "6444 8071 9352 6414",
        "6494807193526413",
        "6548 0719 3526 4181",
        "6248071935264184",
        "62480719352641801",
        "6248071935264180738",
        "5048 0719 3526 4188",
        "56480719352640",
        "574807193526419",
        "584807193526418075",
        "6348071935264180736",
        "6748 0719 3526 4189",
    ],
)
def test_a_card_of_the_other_networks_is_replaced(card: str) -> None:
    texts, names = reduced_texts(NOBODY, f"Paid by {card} in May.")
    assert texts == ["Paid by CARD_1 in May."]
    assert names == {"CARD_1": card}


@pytest.mark.parametrize(
    "text",
    [
        # Wrong checksums
        "30048071935268",
        "6444 8071 9352 6415",
        "6748071935264188",
        # 13 digits that pass the checksum: airline tickets
        "tickets 5012345678908 and 5632345678903",
        "tickets 6502345678907, 6252345678909 and 6762345678907",
        "tickets 3012345678900 and 3892345678905",
        # No network of the list
        "7048071935264184",
        "9148071935264189",
        "1248071935264185",
    ],
)
def test_other_long_numbers_stay(text: str) -> None:
    assert reduced_texts(NOBODY, text) == ([text], {})


@pytest.mark.parametrize(
    "words",
    [
        "phone number",
        "Phone number:",
        "mob",
        "Mob.",
        "ph",
        "Ph:",
        "fax",
        "FAX:",
        "call him on",
        "Ring her",
        "call them at",
        "whatsapp her on",
    ],
)
@pytest.mark.parametrize("number", ["6975550142", "697 555 0142"])
def test_more_words_for_a_phone_are_known(words: str, number: str) -> None:
    text = f"Please {words} {number}, thanks."
    assert reduced_texts(NOBODY, text) == (
        [f"Please {words} PHONE_1, thanks."],
        {"PHONE_1": number},
    )


@pytest.mark.parametrize(
    "text",
    [
        "graph 2345678901, telegraph 2345678901, bmob 2345678901",
        "number 2345678901",
        "ticket number 2345678901",
        "call him 14 days later",
        "call her on 2026-05-10 14:30",
        "ring them about 2345678901",
        "fax 14 pages by 10/05/2026",
        "fax €1,234.56 back",
        "He told him 2345678901",
        "fax 2202345678901",
    ],
)
def test_other_numbers_stay_after_the_new_words(text: str) -> None:
    assert reduced_texts(NOBODY, text) == ([text], {})


# A-13


def test_words_of_a_text_in_capitals_take_no_evidence_out_of_another() -> None:
    detector = Script(proper="REFUND SEAT REMOVAL AGREED WAIVED DUPLICATE")
    text = "The removal was waived, no duplicate, less was agreed."
    assert reduced_texts(detector, "SEAT REMOVAL WAIVED, DUPLICATE AGREED", text)[0][1] == text


def test_a_person_in_capitals_is_still_found_in_lower_case() -> None:
    detector = Script("PRIYA", proper="PRIYA SEAT REMOVAL", function="told")
    texts, names = reduced_texts(detector, "SEAT REMOVAL, PRIYA", "told priya the removal stays")
    assert texts == ["PERSON_1, PERSON_2", "told PERSON_2 the removal stays"]
    assert names == {"PERSON_1": "SEAT REMOVAL", "PERSON_2": "PRIYA"}


def test_told_priya_still_works_when_one_text_marks_her_as_a_person() -> None:
    texts, names = reduced_texts(
        Script("Priya", proper="PRIYA", function="told"), "PRIYA PAID.", "Priya rang.", "told priya"
    )
    assert texts == ["PERSON_1 PAID.", "PERSON_1 rang.", "told PERSON_1"]
    assert names == {"PERSON_1": "PRIYA"}


def test_a_proper_noun_still_spreads_to_words_with_a_capital() -> None:
    texts, _ = reduced_texts(
        Script(proper="Marek", blind=["Missed"]), "Marek paid.", "Missed: Marek, MAREK, marek"
    )
    assert texts == ["PERSON_1 paid.", "Missed: PERSON_1, PERSON_1, marek"]


def test_the_removal_stays_with_the_real_detector(real_detector: Detector) -> None:
    notes = ("REFUND SEAT REMOVAL AS AGREED", "the removal was agreed, less the refund")
    result = reduce_case(make_case(*notes), real_detector)
    assert result.case.notes[1].text == notes[1]


# A-14

_PARTICLES_TEXT = "de la del della di da van von der den bin al el dos le"
PARTICLES = _PARTICLES_TEXT.split()


@pytest.mark.parametrize("particle", PARTICLES)
def test_a_particle_between_two_name_words_belongs_to_the_name(particle: str) -> None:
    name = f"Maria {particle} Sandoval"
    texts, names = reduced_texts(
        Script("Maria Sandoval", function=particle), f"For {name}'s card.", "Sandoval paid."
    )
    assert texts == ["For PERSON_1's card.", "PERSON_1 paid."]
    assert names == {"PERSON_1": name}


@pytest.mark.parametrize(
    "name", ["Maria de la Sandoval", "Maria Van Der Sandoval", "Maria al-Sandoval"]
)
def test_several_particles_or_other_letters_belong_to_the_name(name: str) -> None:
    texts, names = reduced_texts(Script("Maria Sandoval"), f"{name} paid.")
    assert texts == ["PERSON_1 paid."]
    assert names == {"PERSON_1": name}


@pytest.mark.parametrize("marks", ["Maria Sandoval", "Maria de la Sandoval"])
def test_a_particle_does_not_spread(marks: str) -> None:
    text = "Refund de facto due, a la carte, de la."
    texts, _ = reduced_texts(
        Script(marks, blind=["Refund"]), "Maria de la Sandoval paid.", text, "Refund La, De"
    )
    assert texts == ["PERSON_1 paid.", text, "Refund La, De"]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Maria la paid", "PERSON_1 la paid"),
        ("the van Sandoval hired", "the van PERSON_1 hired"),
        ("in the bin. Maria rang", "in the bin. PERSON_1 rang"),
        ("Maria, de Sandoval", "PERSON_1, de PERSON_2"),
        ("Maria and la Sandoval", "PERSON_1 and la PERSON_2"),
        ("Maria. Den Sandoval", "PERSON_1. Den PERSON_2"),
    ],
)
def test_a_particle_with_a_name_on_one_side_only_stays(text: str, expected: str) -> None:
    assert reduced_text(Script("Maria Sandoval"), text) == expected


REMOVED = {
    "braille blank": "\u2800",
    "private use, first": "\ue000",
    "private use, last": "\uf8ff",
    "private plane 15": "\U000f0000",
    "private plane 16": "\U0010fffd",
}


@pytest.mark.parametrize("hidden", REMOVED.values(), ids=REMOVED.keys())
def test_a_blank_or_private_character_splits_nothing(hidden: str) -> None:
    secret = f"{hidden.join('Anton')} paid by {hidden.join('4111 1111 1111 1111')}{hidden}."
    secret += f" {hidden.join('PERSON_1')}"
    detector = Script("Anton")
    result = reduce_case(
        make_case(secret, references={i: secret for i in texts_of(CASE)}), detector
    )
    assert set(texts_of(result.case).values()) == {"PERSON_1 paid by CARD_1. [placeholder]"}
    assert result.names == {"PERSON_1": "Anton", "CARD_1": "4111 1111 1111 1111"}
    assert not any(hidden in text for text in detector.calls)


def test_other_braille_and_symbols_stay() -> None:
    text = "⠓⠊ ■ → ✓"
    assert reduced_text(NOBODY, text) == text


SECRET = "Anton Sellerby wants his money"


def _token(**changes: object) -> list[Any]:
    """An answer with one token, changed."""
    fields: dict[str, Any] = {
        "start": 0,
        "end": 5,
        "person": True,
        "proper": True,
        "function_word": False,
    }
    return [Token(**(fields | changes))]


@pytest.mark.parametrize(
    "answer",
    [
        lambda _: _token(start="0"),
        lambda _: _token(end="5"),
        lambda _: _token(start=0.0),
        lambda _: _token(end=5.0),
        lambda _: _token(start=None),
        lambda _: _token(end=float("nan")),
        lambda _: _token(start=4, end=2),
        lambda _: _token(start=-3),
        lambda _: _token(person="no"),
        lambda text: _token(proper=text),
        lambda _: _token(function_word=None),
        lambda text: [text],
        lambda _: [(0, 5, True, True, False)],
        lambda text: [{"start": 0, "end": 5, "text": text}],
        lambda text: text,
        lambda _: 5,
    ],
)
def test_an_answer_of_a_wrong_type_is_the_one_error(answer: Callable[[str], object]) -> None:
    with pytest.raises(DetectorFailed) as caught:
        reduce_case(make_case(SECRET), answer)  # type: ignore[arg-type]
    error = caught.value
    assert (error.__cause__, error.__context__) == (None, None)
    assert not any(word in f"{error} {error!r} {error.args}" for word in SECRET.split())


# With the real detector


def test_airline_text_with_the_real_detector(real_detector: Detector) -> None:
    notes = (
        "1SELLERBY/ANTON MR BA0417 14MAY REFUND 120.00 EUR",
        "Anton Sellerby rang on 14 May, call him on 697.555.0142.",
        "Omar bin Haddad paid by 3848 071935 2643, form R.",
    )
    result = reduce_case(make_case(*notes), real_detector)
    first, second, third = (note.text for note in result.case.notes)
    assert first.startswith("1 PERSON_1 MR ")
    assert first.endswith("14MAY REFUND 120.00 EUR")
    assert "BA0417" in first
    assert second == "PERSON_1 rang on 14 May, call him on PHONE_1."
    assert third.endswith(" paid by CARD_1, form R.")
    assert "Haddad" not in third


# A-15


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("4111111111111111EUR", "CARD_1 EUR"),
        ("Mail a@example.com, 1SELLERBY/ANTONMR", "Mail EMAIL_1, 1 PERSON_1 MR"),
        ("PETRAKIS20260314", "PERSON_1 20260314"),
        ("_PETRAKIS_ (PETRAKIS)", "_PERSON_1_ (PERSON_1)"),
    ],
)
def test_a_placeholder_never_touches_a_letter_or_a_digit(text: str, expected: str) -> None:
    texts, names = reduced_texts(Script("PETRAKIS PETRAKIS20260314"), text)
    assert texts == [expected]
    assert not any(value in restore(expected, names) for value in ("PERSON_", "CARD_", "EMAIL_"))


# A-17

_TRADE = """
    penalty penalties departure arrival cancellation cancelled canceled approved declined rejected
    pending confirmed closed open paid due less non ref rfnd tkt pnr pax ord yq yr tax taxes waiver
    waived code duplicate payout voucher credit debit balance total amount invoice merchant fraud
    dispute disputed policy rules rule partial full original urgent attention account bank
"""
TRADE_WORDS = _TRADE.split()


@pytest.mark.parametrize("word", TRADE_WORDS)
def test_a_word_of_the_trade_is_never_a_name(word: str) -> None:
    forms = [word, word.capitalize(), word.upper()]
    text = " / ".join(f"see {form} here" for form in forms)
    marks = " ".join(forms)
    assert reduced_texts(Script(marks, proper=marks), text) == ([text], {})


@pytest.mark.parametrize("code", ["PLN", "SEK", "DKK", "NOK", "CZK", "HUF", "TRY", "JPY", "AED"])
def test_other_currencies_beside_an_amount_stay(code: str) -> None:
    text = f"{code} 640.00 is due, 12.50 {code} is paid"
    assert reduced_texts(Script(code, proper=code), text) == ([text], {})


@pytest.mark.parametrize(
    "before",
    [
        "form",
        "form:",
        "Form no.",
        "form no",
        "FORM -",
        "form-",
        "forms R and",
        "forms R,",
        "Form #",
    ],
)
def test_a_form_letter_before_a_name_stays(before: str) -> None:
    joint = "" if before.endswith("-") and not before.endswith(" -") else " "
    text = f"See {before}{joint}K Juno Pell."
    expected = f"See {before}{joint}K PERSON_1."
    marks = "Juno Pell K"
    assert reduced_texts(Script(marks, proper="R"), text) == ([expected], {"PERSON_1": "Juno Pell"})


def test_a_name_before_a_word_of_the_trade_is_still_replaced() -> None:
    text = "REFUND FOR MARIA GEORGIOU APPROVED EUR 145.00"
    detector = Script("MARIA GEORGIOU", proper="APPROVED REFUND")
    assert reduced_text(detector, text) == "REFUND FOR PERSON_1 APPROVED EUR 145.00"
