"""D-3 and D-7: email addresses, phones, cards and IBANs go; the evidence stays."""

import random

import pytest
from p1_support import CASE, NOBODY, SHOWN_ORDER, Script, reduced_text, reduced_texts

from recon.domain import Note
from recon.facts import RefundCase
from recon.privacy import reduce_case

# Numbers from the documentation of card networks and banks, and numbers reserved for examples.
EMAILS = [
    "anton@example.com",
    "Anton.Sellerby+refund@mail.example.co.uk",
    "a_b-c@example-air.org",
    "o'brien@example.com",
    "γιώργος@example.gr",
    "person_1@example.com",
]
PHONES = [
    "+30 210 123 4567",
    "+302101234567",
    "+44 (0)20 7946 0958",
    "+1-202-555-0143",
    "+30.210.123.4567",
    "0044 20 7946 0958",
    "00442079460958",
    "020 7946 0958",
    "02079460958",
    "020-7946-0958",
]
CARDS = [
    "4111 1111 1111 1111",
    "4111-1111-1111-1111",
    "4111111111111111",
    "5555 5555 5555 4444",
    "2223 0000 4841 0010",
    "3782 822463 10005",
    "6011111111111117",
    "3530111333300000",
    "3622 720627 1667",
    "4222222222222",
]
IBANS = [
    "GB82 WEST 1234 5698 7654 32",
    "GB82WEST12345698765432",
    "gb82west12345698765432",
    "DE89 3704 0044 0532 0130 00",  # 0044 0532 ... looks like a phone number
    "GR16 0110 1250 0000 0001 2300 695",
    "FR14 2004 1010 0505 0001 3M02 606",
    "NO93 8601 1117 947",
    "NL91ABNA0417164300",
]
PLANTED = [
    *(("EMAIL", value) for value in EMAILS),
    *(("PHONE", value) for value in PHONES),
    *(("CARD", value) for value in CARDS),
    *(("IBAN", value) for value in IBANS),
]


@pytest.mark.parametrize(("kind", "value"), PLANTED)
@pytest.mark.parametrize(
    "text", ["Use {} today.", "{}", "Is it {}?", "Mine ({}), please.", "Now: {}.\nThanks"]
)
def test_a_value_is_replaced_whole(kind: str, value: str, text: str) -> None:
    texts, names = reduced_texts(NOBODY, text.format(value))
    assert texts == [text.format(f"{kind}_1")]
    assert names == {f"{kind}_1": value}


def test_a_phone_with_its_area_in_brackets_leaves_no_digit() -> None:
    result = reduced_text(NOBODY, "Ring (020) 7946 0958 now")
    assert "PHONE_1" in result
    assert not any(digits in result for digits in ("020", "7946", "0958"))


@pytest.mark.parametrize("following", [" PAID TODAY", " paid today", " AND 2 MORE", ", ok"])
@pytest.mark.parametrize("iban", ["GB82 WEST 1234 5698 7654 32", "NO93 8601 1117 947"])
def test_an_iban_ends_where_its_checksum_fits(iban: str, following: str) -> None:
    assert reduced_text(NOBODY, f"To {iban}{following}") == f"To IBAN_1{following}"


@pytest.mark.parametrize(
    "text",
    [
        # Amounts
        "€1,234.56 paid, €91 kept, €705.10 due, -€40.00 left, €0.50 off",
        "1.234,56 € and € 1 234 567.89",
        "+€40.00 or +40.00",
        # Dates and times
        "2026-05-10",
        "10/05/2026, 10.05.2026 and 05-10-2026",
        "2026-05-10 2026-05-12 2026-05-14",
        "05/10/2026 14:30",
        "01.02.2026 14:30",
        "03-04-2026 05-04-2026",
        "2026-05-10T14:30:00 to 2026-05-10 09:45",
        "Matteo emailed 18 May, open 09:30-10:45",
        # Ticket, order and other numbers
        "ticket 2201234567890",
        "ticket 2202345678901",
        "ticket 220-2345678901",
        "order 0012345, approval 0417, reference 25610, policy 7.3, 14 days, codes 14 and 52",
        "file 12345678901234567890123",
        # A wrong checksum
        "4111 1111 1111 1112",
        "GB83 WEST 1234 5698 7654 32",
    ],
)
def test_near_misses_stay(text: str) -> None:
    assert reduced_texts(NOBODY, text) == ([text], {})


@pytest.mark.parametrize(
    "number", ["3902345678902", "2202345678908", "2352345678901", "6182345678908"]
)
def test_a_ticket_number_that_passes_the_card_checksum_stays(number: str) -> None:
    # 13 digits that begin with an airline's code. Only a card that begins with 4 can have 13.
    text = f"ticket {number} of 12 May"
    assert reduced_texts(NOBODY, text) == ([text], {})


@pytest.mark.parametrize("text", ["15 Feb", "Feb 15", "3 Sept 2026", "from 2 Mar to 9 Apr"])
def test_a_month_in_short_beside_a_number_is_a_date(text: str) -> None:
    marks = "Feb Sept Mar Apr"
    assert reduced_texts(Script(proper=marks), text) == ([text], {})


@pytest.mark.parametrize("text", ["EUR 1,234.50 is due", "1,234.50 EUR is due", "USD 91 is due"])
def test_a_currency_code_beside_an_amount_belongs_to_the_amount(text: str) -> None:
    assert reduced_texts(Script(proper="EUR USD"), text) == ([text], {})


def test_the_ids_of_a_case_are_no_phone_or_card_numbers() -> None:
    text = f"See {' '.join(SHOWN_ORDER)}, note-00000001, case-00288b24."
    assert reduced_texts(NOBODY, text) == ([text], {})


def test_ids_of_only_digits_stay() -> None:
    draw = random.Random(20261227)  # noqa: S311
    for _ in range(200):
        number = f"{draw.randrange(10**8):08d}"
        for digits in (number, f"0{number[1:]}", f"00{number[2:]}"):
            payment = CASE.payment.model_copy(update={"id": f"payment-{digits}"})
            note = Note(id=f"note-{digits}", text=f"payment-{digits} note-{digits} {digits[:4]}")
            case = CASE.model_copy(update={"payment": payment, "notes": (note,)})
            assert reduce_case(RefundCase.model_validate(case.model_dump()), NOBODY).case == case


# Overlaps, and one pass


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("4000 0200 0000 0000 was charged", "CARD_1 was charged"),  # 0200 0000 0000 inside
        ("DE89370400440532013000", "IBAN_1"),
        ("mail 02079460958@example.com", "mail EMAIL_1"),
        ("mail 4111111111111111@example.com", "mail EMAIL_1"),
    ],
)
def test_the_longest_of_overlapping_matches_wins(text: str, expected: str) -> None:
    assert reduced_text(NOBODY, text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("4111 1111 1111 1111 5555 5555 5555 4444", "CARD_1 CARD_2"),
        ("4111 1111 1111 1111 123", "CARD_1 123"),  # the code on the back
        ("4111 1111 1111 1111 12/28", "CARD_1 12/28"),
        ("GB82 WEST 1234 5698 7654 32 DE89 3704 0044 0532 0130 00", "IBAN_1 IBAN_2"),
        ("GB82WEST12345698765432 or DE89370400440532013000", "IBAN_1 or IBAN_2"),
        ("+30 210 123 4567 +44 20 7946 0958", "PHONE_1 PHONE_2"),
        ("+1 202 555 0143 2026-05-10", "PHONE_1 2026-05-10"),
        ("2026-05-10 020 7946 0958", "2026-05-10 PHONE_1"),
    ],
)
def test_numbers_side_by_side_are_told_apart(text: str, expected: str) -> None:
    assert reduced_text(NOBODY, text) == expected


def test_a_name_inside_an_email_address_is_part_of_the_address() -> None:
    texts, names = reduced_texts(
        Script("Anton Sellerby anton sellerby"),
        "Anton Sellerby, anton.sellerby@example.com, rang. Anton Sellerby anton@example.com",
    )
    assert texts == ["PERSON_1, EMAIL_1, rang. PERSON_1 EMAIL_2"]
    assert names == {
        "PERSON_1": "Anton Sellerby",
        "EMAIL_1": "anton.sellerby@example.com",
        "EMAIL_2": "anton@example.com",
    }


def test_nothing_inside_a_placeholder_is_replaced_again() -> None:
    # A caller whose name is a word of a placeholder, in a text that gets all five.
    detector = Script("Email Phone Card Iban Person Kirsten", proper="EMAIL PHONE CARD IBAN PERSON")
    text = (
        "Kirsten: a@example.com, +30 210 123 4567, 4111 1111 1111 1111, GB82WEST12345698765432, "
        "b@example.com"
    )
    assert reduced_text(detector, text) == "PERSON_1: EMAIL_1, PHONE_1, CARD_1, IBAN_1, EMAIL_2"


def test_each_kind_counts_for_itself_by_first_appearance_in_the_case() -> None:
    texts, _ = reduced_texts(
        NOBODY,
        "b@example.com then a@example.com and +30 210 123 4567",
        "0044 20 7946 0958, a@example.com, c@example.com, +30 210 123 4567",
    )
    assert texts == ["EMAIL_1 then EMAIL_2 and PHONE_1", "PHONE_2, EMAIL_2, EMAIL_3, PHONE_1"]


@pytest.mark.parametrize(
    ("first", "second", "placeholder"),
    [
        ("4111 1111 1111 1111", "4111-1111-1111-1111", "CARD_1"),
        ("+30 210 123 4567", "+302101234567", "PHONE_1"),
        ("GB82 WEST 1234 5698 7654 32", "gb82west12345698765432", "IBAN_1"),
        ("Anton@Example.com", "anton@example.com", "EMAIL_1"),
    ],
)
def test_one_value_in_two_spellings_is_one_placeholder(
    first: str, second: str, placeholder: str
) -> None:
    texts, names = reduced_texts(NOBODY, f"{first}, again {second}.")
    assert texts == [f"{placeholder}, again {placeholder}."]
    assert names == {placeholder: first}
