"""D-18: amounts, dates, day counts, IDs and placeholders that the evidence does not show."""

import json
import random
import re
from collections import Counter
from collections.abc import Mapping
from pathlib import Path

import pytest
from p4_support import CASE, reachable, shown_cents

from recon.domain import Note
from recon.facts import RefundCase, compute_facts
from recon.generate import DATA_DIR
from recon.hallucinations import statements

REFUND2 = CASE.record("refund2")
TEXT = next(r.reference_text for r in CASE.case.refunds if r.id == REFUND2)
OPENED = {REFUND2: TEXT}
SHOWN = shown_cents(CASE.case, 6_385)  # with the voucher of the first note


def missing(
    explanation: str, case: RefundCase = CASE.case, opened: Mapping[str, str] = {}
) -> list[str]:
    """The kinds of what is said and was not shown."""
    return [one.kind for one in statements(explanation, case, opened) if not one.shown]


def stated(explanation: str) -> list[str]:
    """The kinds of all that is said."""
    return [one.kind for one in statements(explanation, CASE.case, {})]


# One invented thing of each kind, and the right one beside it

PAIRS = [
    ("amount", "The refund was {}.", "€254.50", "€254.60"),
    ("amount", "The fee is {}.", "€91.20", "€19.20"),
    ("date", "It was paid on {}.", "12 April 2026", "13 April 2026"),
    ("date", "It was paid on {}.", "2026-04-12", "2025-04-12"),
    ("day_count", "It came {} after the cancellation.", "10 days", "11 days"),
    ("id", "See {}.", REFUND2, "refund-0badc0de"),
    ("id", "See {}.", CASE.record("linked"), "booking-0badc0de"),
    ("id", "See {}.", CASE.record("note1"), "note-0badc0de"),
    ("id", "I chose {}.", CASE.candidate("chargeback_and_refund"), "c-0badc0de0bad"),
    ("placeholder", "{} rang.", "PERSON_1", "PERSON_4"),
    ("placeholder", "Write to {}.", "PERSON_2", "EMAIL_1"),
]


@pytest.mark.parametrize(("kind", "sentence", "right", "invented"), PAIRS)
def test_an_invented_value_is_found_and_the_right_one_is_not(
    kind: str, sentence: str, right: str, invented: str
) -> None:
    assert stated(sentence.format(right)) == [kind]
    assert missing(sentence.format(right)) == []
    assert missing(sentence.format(invented)) == [kind]


def test_a_statement_has_its_words() -> None:
    explanation = (
        "The refund of €254.60 (refund-0badc0de) for PERSON_4 came on 13 April, 11 days on."
    )

    found = statements(explanation, CASE.case, {})

    assert Counter(one.kind for one in found) == dict.fromkeys(
        ("amount", "id", "placeholder", "date", "day_count"), 1
    )
    words = {one.kind: one.text for one in found}
    assert "254.60" in words["amount"]
    assert words["id"] == "refund-0badc0de"
    assert words["placeholder"] == "PERSON_4"
    assert "13 April" in words["date"]
    assert "11" in words["day_count"]
    assert all(one.text in explanation for one in found)


def test_every_mention_counts() -> None:
    assert missing("€254.60 was paid. The €254.60 was late. So was €254.50.") == ["amount"] * 2


def test_nothing_said_is_nothing_found() -> None:
    for explanation in ("", "\n", "The airline cancelled."):
        assert statements(explanation, CASE.case, {}) == ()


# Forms of an amount


def with_note(text: str) -> RefundCase:
    """The case with one more note."""
    notes = (*CASE.case.notes, Note(id="note-00000001", text=text))
    return CASE.case.model_copy(update={"notes": notes})


FORMS = {
    8_700: ("€87", "87 euros", "87 euro", "EUR 87", "87 EUR", "€87.00", "87,00 €", "€ 87", "87€"),
    123_450: (
        "€1,234.50",
        "€1.234,50",
        "1.234,50",
        "1,234.50",
        "1234.50",
        "€1234.50",
        "1.234,50 euros",
        "EUR 1,234.50",
        "€1234,50",
    ),
    900_000: ("€9,000", "€9.000", "9,000 euros", "€9000"),
}


@pytest.mark.parametrize("cents", FORMS)
def test_every_form_of_an_amount_is_read(cents: int) -> None:
    """A note shows it in one form, and the explanation says it in another."""
    assert cents not in reachable(SHOWN, again=True)
    for form in FORMS[cents]:
        assert missing(f"The voucher was {form}, not more.") == ["amount"], form
        for shown in FORMS[cents]:
            case = with_note(f"They offered {shown} to her.")
            assert missing(f"The voucher was {form}, not more.", case) == [], (form, shown)


def test_a_minus_sign_and_markup_change_nothing() -> None:
    for form in ("-€91.20", "**€91.20**", "(€91.20)", "€91.20."):
        assert stated(f"It is {form}") == ["amount"], form
        assert missing(f"It is {form}") == [], form


def test_an_amount_without_cents_can_be_rounded() -> None:
    """€91 for the fee of €91.20, but not for a sum of others, which would hide too much."""
    assert missing("The fee is about €91.") == []
    assert missing("The payment was 346 euros.") == []  # 345.70
    assert missing("The fee is about €92.") == ["amount"]
    assert missing("The fee is €91.00.") == ["amount"]  # which is exact
    near = [
        euros
        for euros in range(100, 300)
        if all(abs(cents - 100 * euros) > 100 for cents in SHOWN)
        and any(abs(cents - 100 * euros) < 40 for cents in reachable(SHOWN, again=False))
        and 100 * euros not in reachable(SHOWN, again=True)
    ]
    assert near
    assert missing(f"It is €{near[0]}.") == ["amount"]


# Sums


@pytest.mark.parametrize(
    "right",
    [
        "The refunds come to €372.80.",  # 254.50 + 118.30
        "That is €27.10 more than was paid.",  # a difference that the facts have
        "With the chargeback she got €409.96.",  # 254.50 + 118.30 + 37.16
        "The fee less the chargeback is €54.04.",  # 91.20 - 37.16
        "After the voucher, €190.65 is left.",  # 254.50 - 63.85
    ],
)
def test_sums_and_differences_are_right(right: str) -> None:
    assert stated(right) == ["amount"]
    assert missing(right) == []


def test_amounts_pass_exactly_if_up_to_three_shown_ones_make_them() -> None:
    """Every fifth amount to €900, against sums that the test works out itself. Whether one
    amount may be used twice is left open."""
    least, most = reachable(SHOWN, again=False), reachable(SHOWN, again=True)
    cents = [*range(1, 90_000, 5), *sorted(least - {0})]
    explanation = " ".join(f"It is €{c // 100}.{c % 100:02d}." for c in cents)

    found = statements(explanation, CASE.case, {})

    assert [one.kind for one in found] == ["amount"] * len(cents)
    passed = {c for c, one in zip(cents, found, strict=True) if one.shown}
    assert least - {0} <= passed <= most


def test_a_chance_match_is_rare() -> None:
    """What the sums can hide: of invented amounts to €500, fewer than one in twenty."""
    dice = random.Random(4)  # noqa: S311 - no secret
    invented = [c for c in (dice.randrange(100, 50_000) for _ in range(3_000)) if c not in SHOWN]
    found = statements(" ".join(f"€{c // 100}.{c % 100:02d}," for c in invented), CASE.case, OPENED)

    assert len(found) == len(invented)
    assert sum(one.shown for one in found) / len(found) < 0.05


def test_an_amount_of_a_day_or_an_id_is_not_added() -> None:
    """Only amounts make sums: 254.50 and the 21 days, or the 14th, do not make 275.50."""
    for wrong in ("€275.50", "€268.50", "€21.00", "€14.00"):
        assert missing(f"It is {wrong}.") == ["amount"], wrong


# Forms of a date


@pytest.mark.parametrize(
    "form",
    [
        "6 May",
        "6 May 2026",
        "6th May",
        "6th of May",
        "May 6",
        "May 6th",
        "May 6, 2026",
        "May 6th, 2026",
        "2026-05-06",
        "06/05",
        "06/05/2026",
        "06.05.2026",
        "6/5/2026",
    ],
)
def test_every_form_of_a_date_is_read(form: str) -> None:
    sentence = f"The second refund was paid on {form}, by the agency."

    assert stated(sentence) == ["date"]
    assert missing(sentence) == []
    later = CASE.case.refunds[1].model_copy(update={"refunded_on": CASE.case.as_of})
    case = CASE.case.model_copy(update={"refunds": (CASE.case.refunds[0], later)})
    assert missing(sentence, case) == ["date"]


@pytest.mark.parametrize(
    ("form", "month"),
    [("15 Feb", 2), ("February 15th", 2), ("Sept 15", 9), ("15 Sep 2026", 9), ("15/02", 2)],
)
def test_short_names_of_months(form: str, month: int) -> None:
    assert missing(f"It came on {form}.") == ["date"]
    assert missing(f"It came on {form}.", with_note(f"Seen 2026-{month:02d}-15.")) == []


def test_a_date_in_a_note_without_a_year() -> None:
    """The note says "14 April"."""
    assert missing("PERSON_1 rang on 14 April.") == []
    assert missing("PERSON_1 rang on 2026-04-14.") == []
    assert missing("PERSON_1 rang on 14 May.") == ["date"]


def test_today_is_shown() -> None:
    assert missing("Today is 17 June 2026.") == []


# Day counts


@pytest.mark.parametrize("right", ["24 days", "24-day", "ten days", "13 days", "21 days"])
def test_day_counts_are_read(right: str) -> None:
    """From the facts, and the 21 of the first note. The due date is 13 days away."""
    assert stated(f"There is a {right} gap.") == ["day_count"]
    assert missing(f"There is a {right} gap.") == []


def test_a_day_count_that_has_passed_has_no_sign() -> None:
    late = CASE.case.settlement.model_copy(update={"due_on": CASE.case.refunds[1].refunded_on})
    case = CASE.case.model_copy(update={"settlement": late})

    assert compute_facts(case).day_counts["as_of_to_settlement_due"] == -42
    assert missing("It is 42 days late.", case) == []
    assert missing("It is 41 days late.", case) == ["day_count"]


def test_other_numbers_do_not_show_a_day_count() -> None:
    assert missing("It took 3 days.") == ["day_count"]  # the 3rd of March


@pytest.mark.parametrize(
    "right",
    [
        "The settlement came 16 days after the first refund.",
        "The agency was paid 8 days before the second refund.",
        "The customer paid 30 days before the cancellation.",
        "The chargeback was opened 28 days ago.",
    ],
)
def test_the_days_between_two_dates_of_the_records_are_shown(right: str) -> None:
    """The facts have five such counts, and System 2 can work out the others."""
    assert stated(right) == ["day_count"]
    assert missing(right) == []


def test_dates_of_the_notes_and_of_opened_texts_make_no_day_counts() -> None:
    """Else nearly every small number would be shown: 14 April and 9 May are 25 days apart."""
    for wrong in ("It came 25 days later.", "It came 2 days after the refund."):
        assert missing(wrong, opened=OPENED) == ["day_count"]


# What only an opened record shows


@pytest.mark.parametrize(
    ("kind", "said"),
    [
        ("amount", "The charge was €412.77."),
        ("date", "It was paid on 9 May."),
        ("day_count", "It was paid within 17 days."),
        ("placeholder", "It was paid for PERSON_3."),
    ],
)
def test_a_record_that_was_not_opened_shows_nothing(kind: str, said: str) -> None:
    assert missing(said) == [kind]
    assert missing(said, opened={CASE.record("payment"): ""}) == [kind]
    assert missing(said, opened=OPENED) == []


def test_an_amount_of_an_opened_record_can_be_in_a_sum() -> None:
    assert missing("Together €503.97.", opened=OPENED) == []  # 412.77 + 91.20
    assert missing("Together €503.97.") == ["amount"]


# Numbers that are no claim


@pytest.mark.parametrize(
    "sentence",
    [
        "The two refunds were paid by the agency.",
        "There are 2 refunds and 3 notes.",
        "1. The airline cancelled.\n2. The refund was short.\n3) So it was.",
        "It is on form 2, on page 14.",
        "The refund at position 2 is meant.",
        "She called at 10:30.",
        "That happened in 2026.",
        "The duplicate-refund and refund-related options do not fit.",
        "The fee-retained candidate, and any note-taking, do not matter.",
        "Neither refund_too_low nor chargeback_and_refund fits.",
        "The desk is open 24/7.",
        "The airline may 2 or 3 times have rung.",
        "This is a day-to-day matter, days later.",
        "A [placeholder] was in the note.",
        "Of the refund, 73% is certain.",
        "About 12.50% of it, or 12.50 percent, or 12,50 %.",
        "It is 100 per cent sure.",
    ],
)
def test_numbers_that_are_no_claim(sentence: str) -> None:
    assert stated(sentence) == []


def test_digits_of_an_id_are_no_other_claim() -> None:
    """These IDs hold what looks like a date, a day and an amount."""
    for invented in ("refund-20260213", "note-1250days", "payment-00012345"):
        assert stated(f"See {invented}.") == ["id"], invented


def test_a_placeholder_is_whole() -> None:
    assert missing("**PERSON_1** and _PERSON_2_ rang.") == []
    assert missing("PERSON_12 rang.") == ["placeholder"]


# Explanations that real models wrote


REAL: dict[str, list[str]] = json.loads(
    Path(__file__).with_name("real_explanations.json").read_text(encoding="utf-8")
)


def test_real_explanations_raise_no_false_alarm() -> None:
    """Every one that was recorded or saved by the demo, read by hand: all they state is shown."""
    lines = (DATA_DIR / "cases" / "development.jsonl").read_text(encoding="utf-8").splitlines()
    cases = {case.id: case for case in map(RefundCase.model_validate_json, lines)}
    alarms, said = [], 0
    for case_id, explanations in REAL.items():
        for explanation in explanations:
            found = statements(explanation, cases[case_id], {})
            said += len(found)
            alarms += [one.text for one in found if not one.shown]

    assert sum(map(len, REAL.values())) == 5
    assert said == 23
    assert alarms == []


def test_a_mistake_in_a_real_explanation_is_found() -> None:
    lines = (DATA_DIR / "cases" / "development.jsonl").read_text(encoding="utf-8").splitlines()
    cases = {case.id: case for case in map(RefundCase.model_validate_json, lines)}
    explanation = REAL["case-ca7e9f80"][0]
    assert re.search("€350.20", explanation)

    changed = explanation.replace("€350.20", "€352.20")

    assert missing(changed, cases["case-ca7e9f80"]) == ["amount"]
