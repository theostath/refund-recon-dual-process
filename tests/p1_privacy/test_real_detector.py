"""AC-P1 and AC-P2 with the language model of production, loaded once."""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from itertools import pairwise

import pytest
from p1_labels import NAME_WORDS, WORD, is_initial
from p1_support import (
    all_words_gone,
    cleaned,
    make_case,
    read_cases,
    replaced_ranges,
    texts_of,
)

from recon.domain import Note
from recon.facts import RefundCase
from recon.privacy import Detector, Reduced, reduce_case
from recon.system1 import euros_text

Reductions = list[tuple[RefundCase, Reduced]]


@pytest.fixture(scope="module")
def development(real_detector: Detector) -> Reductions:
    """The development cases with their reductions."""
    return [(case, reduce_case(case, real_detector)) for case in read_cases("development")]


# AC-P1


def test_the_detector_finds_the_names_of_the_development_texts(
    real_detector: Detector, capsys: pytest.CaptureFixture[str]
) -> None:
    texts = {cleaned(t) for c in read_cases("development") for t in texts_of(c).values() if t}
    total, missed = 0, Counter[str]()
    for text in sorted(texts):
        tokens = real_detector(text)
        for word in WORD.finditer(text):
            if word[0] not in NAME_WORDS:
                continue
            total += 1
            found = any(
                (t.person or (t.proper and word[0][0].isupper()))
                for t in tokens
                if t.start < word.end() and word.start() < t.end
            )
            missed[word[0]] += not found
    share = 1 - missed.total() / total
    with capsys.disabled():
        print(f"\nAC-P1 detector, {len(texts)} texts: {share:.1%} of {total} name words", +missed)
    assert share >= 0.98


def test_the_reduction_of_the_development_cases(
    development: Reductions, capsys: pytest.CaptureFixture[str]
) -> None:
    names, others = 0, 0
    missed, wrong = Counter[str](), Counter[str]()
    for case, reduced in development:
        after = texts_of(reduced.case)
        for record_id, original in texts_of(case).items():
            text = cleaned(original)
            ranges = replaced_ranges(text, after[record_id])
            for word in WORD.finditer(text):
                if is_initial(text, word):
                    continue  # part of a name, but no name word: counted nowhere
                replaced = any(a < word.end() and word.start() < b for a, b in ranges)
                if word[0] in NAME_WORDS:
                    names += 1
                    missed[word[0]] += not replaced
                else:
                    others += 1
                    wrong[word[0]] += replaced
    found, lost = 1 - missed.total() / names, wrong.total() / others
    with capsys.disabled():
        print(f"\nAC-P1 reduction, {len(development)} cases: {found:.1%} of {names} name words,")
        print(f"  {wrong.total()} of {others} other words replaced = {lost:.2%}", +missed, +wrong)
    assert found >= 0.98
    assert lost <= 0.005


def test_the_development_cases_keep_their_evidence(development: Reductions) -> None:
    kept = ["form R", "Form R", "form K", "18 May", "Monday", "0417", "Policy 7.3", "14", "52"]
    before = "\n".join(cleaned(t) for case, _ in development for t in texts_of(case).values())
    after = "\n".join(t for _, reduced in development for t in texts_of(reduced.case).values())
    for part in kept:
        assert before.count(part) > 0
        # Placeholders have numbers of their own, so there may be more of "14" but never less.
        assert after.count(part) >= before.count(part), part


# AC-P2

PLANTED = (
    "Reach me at quist.selma@example.com or +30 210 123 4567.",
    "Old number 0044 20 7946 0958, card 4111 1111 1111 1111, and mail s_q@example.org.",
    "Please pay to IBAN GB82 WEST 1234 5698 7654 32 or DE89370400440532013000, not to my card "
    "5555-5555-5555-4444.",
)
TRACES = "example.com example.org 4567 7946 1111 WEST 7654 DE89 3000 5555 4444 quist selma"


def test_planted_values_are_replaced_in_the_development_cases(real_detector: Detector) -> None:
    for case in read_cases("development"):
        notes = tuple(Note(id=f"note-p{n}", text=text) for n, text in enumerate(PLANTED))
        remark = {"reference_text": " ".join(PLANTED)}
        planted = case.model_copy(
            update={
                "notes": (*case.notes, *notes),
                "settlement": case.settlement.model_copy(update=remark),
            }
        )
        result = reduce_case(planted, real_detector)
        texts = texts_of(result.case)
        for text in (*(texts[n.id] for n in notes), texts[case.settlement.id]):
            assert not [t for t in TRACES.split() if t.casefold() in text.casefold()], text
        kinds = Counter(key.split("_")[0] for key in result.names)
        assert (kinds["EMAIL"], kinds["PHONE"], kinds["CARD"], kinds["IBAN"]) == (2, 2, 2, 2)


def _facts_in_words(case: RefundCase) -> list[str]:
    """Every ID, amount and date of a case, in the forms that a person or our code writes."""
    movements = [
        (case.payment.id, case.payment.amount_cents, case.payment.paid_on),
        *((r.id, r.amount_cents, r.refunded_on) for r in case.refunds),
        *((c.id, c.amount_cents, c.opened_on) for c in case.chargebacks),
        (case.settlement.id, case.settlement.expected_cents, case.settlement.due_on),
        (case.fare_rules.id, case.fare_rules.cancellation_fee_cents, case.booking.cancelled_on),
        *((b.id, b.refund_outstanding_cents, case.as_of) for b in case.linked_bookings),
        (case.booking.id, case.settlement.settled_cents, case.settlement.settled_on or case.as_of),
    ]
    return [
        part
        for record_id, cents, day in movements
        for part in (
            record_id,
            euros_text(cents),
            f"€{cents / 100:,.2f}",
            f"EUR {cents / 100:,.2f}",
            day.isoformat(),
            f"{day:%d/%m/%Y}",
            f"{day.day} {day:%b}",
            f"{day.day} {day:%B %Y}",
        )
    ]


@pytest.mark.parametrize("split", ["clear", "development"])
def test_no_id_amount_or_date_of_a_served_case_is_replaced(
    split: str, real_detector: Detector
) -> None:
    for case in read_cases(split):
        parts = [case.id, *_facts_in_words(case)]
        groups = [parts[i : i + 8] for i in range(0, len(parts), 8)]
        notes = tuple(
            Note(id=f"note-q{n}", text=f"We looked at {', then '.join(group)} and it is right.")
            for n, group in enumerate(groups)
        )
        reduced = reduce_case(case.model_copy(update={"notes": notes}), real_detector).case
        assert [n.text for n in reduced.notes] == [n.text for n in notes]


# The model itself


def test_the_tokens_are_the_words_of_the_text(real_detector: Detector) -> None:
    text = "Will Mark's friend  told him: he will mark the form.\nMark agreed."
    tokens = list(real_detector(text))
    assert all(0 <= t.start < t.end <= len(text) for t in tokens)
    assert all(a.end <= b.start for a, b in pairwise(tokens))
    covered = {i for t in tokens for i in range(t.start, t.end)}
    assert {i for i, c in enumerate(text) if not c.isspace()} <= covered
    by_place = {t.start: t for t in tokens}
    assert by_place[text.index("Mark")].person
    assert by_place[text.index("Mark")].proper
    for word in ("told", "him", "will", "mark", "the"):
        token = by_place[text.index(word)]
        assert (token.function_word, token.person, token.proper) == (True, False, False), word
    assert not by_place[text.index("friend")].function_word


def test_names_of_other_shapes_are_found(real_detector: Detector) -> None:
    notes = (
        "Jonas O'Brien-Smith paid. J. O'Brien-Smith rang about Jean-Luc Moreau's ticket.",
        "An\u200bton Sel\u00adlerby cancelled; anton will call.",
        "Will Mark cancelled. He will mark the form.",
    )
    result = reduce_case(make_case(*notes), real_detector)
    assert [n.text for n in result.case.notes] == [
        "PERSON_1 paid. PERSON_1 rang about PERSON_2's ticket.",
        "PERSON_3 cancelled; PERSON_3 will call.",
        "PERSON_4 cancelled. He will mark the form.",
    ]
    assert all_words_gone(result, "Jonas Brien Smith Jean Luc Moreau Anton Sellerby")


def test_calls_at_the_same_time_give_the_same_results(
    development: Reductions, real_detector: Detector
) -> None:
    chosen = development[:32]
    with ThreadPoolExecutor(max_workers=8) as pool:
        again = list(pool.map(lambda pair: reduce_case(pair[0], real_detector), chosen))
    assert again == [reduced for _, reduced in chosen]
