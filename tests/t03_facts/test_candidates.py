"""Feasibility, amount, records, counterparty and target of each correction type."""

from datetime import date, timedelta

import pytest
from t03_support import (
    AS_OF,
    DUE,
    IN_WINDOW,
    PENDING,
    Row,
    chargeback,
    linked,
    listed,
    make_case,
    refund,
    rows,
)

from recon.domain import Facts
from recon.facts import Refund, compute_facts

LATER = date(2026, 4, 9)
LATEST = date(2026, 4, 12)

PLAIN = ("payment-1", "refund-1")
WITH_FARE = ("fare-1", "payment-1", "refund-1")
BOTH_REFUNDS = ("payment-1", "refund-1", "refund-2")


def of_type(facts: Facts, kind: str) -> list[Row]:
    """The rows of one type, sorted."""
    return sorted(row for row in listed(facts).elements() if row.type == kind)


def test_clear_case_still_offers_insufficient_evidence() -> None:
    assert listed(compute_facts(make_case())) == rows()


# Payment €200. With a €40 fee, the two dues are €200 and €160.
@pytest.mark.parametrize(
    ("fee", "refunded", "expected"),
    [
        (0, 19_999, [Row("refund_too_low", 1, PLAIN, "customer")]),
        (0, 20_001, [Row("refund_too_high", 1, PLAIN, "customer")]),
        (
            4_000,
            15_999,
            [
                Row("refund_too_low", 4_001, PLAIN, "customer"),
                Row("refund_too_low", 1, WITH_FARE, "customer"),
            ],
        ),
        (
            4_000,
            16_000,
            [
                Row("refund_too_low", 4_000, PLAIN, "customer"),
                Row("fee_retained_correctly", 0, WITH_FARE),
            ],
        ),
        (
            4_000,
            16_001,
            [
                Row("refund_too_low", 3_999, PLAIN, "customer"),
                Row("refund_too_high", 1, WITH_FARE, "customer"),
            ],
        ),
        (4_000, 20_000, [Row("refund_too_high", 4_000, WITH_FARE, "customer")]),
        (
            4_000,
            20_001,
            [
                Row("refund_too_high", 1, PLAIN, "customer"),
                Row("refund_too_high", 4_001, WITH_FARE, "customer"),
            ],
        ),
    ],
)
def test_refund_against_both_dues(fee: int, refunded: int, expected: list[Row]) -> None:
    facts = compute_facts(make_case(fee=fee, refunds=(refund(1, refunded),)))
    assert listed(facts) == rows(*expected)


def test_no_refund_yet() -> None:
    facts = compute_facts(make_case(fee=4_000, refunds=()))
    assert listed(facts) == rows(
        Row("refund_too_low", 20_000, ("payment-1",), "customer"),
        Row("refund_too_low", 16_000, ("fare-1", "payment-1"), "customer"),
    )


def test_no_refund_on_a_fare_that_keeps_everything() -> None:
    facts = compute_facts(make_case(fee=20_000, refunds=(), expected=0))
    assert listed(facts) == rows(
        Row("refund_too_low", 20_000, ("payment-1",), "customer"),
        Row("fee_retained_correctly", 0, ("fare-1", "payment-1")),
    )


@pytest.mark.parametrize(
    ("refunds", "repeated"),
    [
        pytest.param((refund(1, 20_000), refund(2, 20_000, LATER)), ["refund-2"], id="later"),
        pytest.param(
            (refund(1, 20_000, LATER), refund(2, 20_000)), ["refund-1"], id="later-by-date-not-id"
        ),
        pytest.param(
            (refund(1, 20_000), refund(2, 20_000)), ["refund-1", "refund-2"], id="two-same-day"
        ),
        pytest.param(
            (refund(1, 20_000), refund(2, 20_000, LATER), refund(3, 20_000, LATEST)),
            ["refund-2", "refund-3"],
            id="three-days",
        ),
        pytest.param(
            (refund(1, 20_000), refund(2, 20_000), refund(3, 20_000)),
            ["refund-1", "refund-2", "refund-3"],
            id="three-same-day",
        ),
        pytest.param(
            (refund(1, 20_000), refund(2, 20_000, LATER), refund(3, 20_000, LATER)),
            ["refund-2", "refund-3"],
            id="original-then-two-same-day",
        ),
        pytest.param((refund(1, 20_000), refund(2, 19_999, LATER)), [], id="one-cent-apart"),
    ],
)
def test_each_possible_repeat_is_a_duplicate(
    refunds: tuple[Refund, ...], repeated: list[str]
) -> None:
    facts = compute_facts(make_case(refunds=refunds))
    assert of_type(facts, "duplicate_refund") == [
        Row("duplicate_refund", 20_000, (record,), "customer") for record in repeated
    ]


def test_duplicate_is_also_a_refund_too_high() -> None:
    facts = compute_facts(make_case(refunds=(refund(1, 20_000), refund(2, 20_000, LATER))))
    assert listed(facts) == rows(
        Row("duplicate_refund", 20_000, ("refund-2",), "customer"),
        Row("refund_too_high", 20_000, BOTH_REFUNDS, "customer"),
    )


def test_two_repeated_amounts_give_a_duplicate_each() -> None:
    refunds = (
        refund(1, 10_000),
        refund(2, 10_000, LATER),
        refund(3, 5_000),
        refund(4, 5_000, LATER),
    )
    facts = compute_facts(make_case(payment=15_000, refunds=refunds, expected=15_000))
    assert of_type(facts, "duplicate_refund") == [
        Row("duplicate_refund", 5_000, ("refund-4",), "customer"),
        Row("duplicate_refund", 10_000, ("refund-2",), "customer"),
    ]


def test_equal_halves_of_the_payment_are_not_a_duplicate() -> None:
    halves = (refund(1, 10_000), refund(2, 10_000, LATER))
    assert listed(compute_facts(make_case(refunds=halves))) == rows()


def test_equal_halves_are_a_possible_duplicate_when_a_fee_could_be_kept() -> None:
    halves = (refund(1, 10_000), refund(2, 10_000, LATER))
    facts = compute_facts(make_case(fee=4_000, refunds=halves))
    assert listed(facts) == rows(
        Row("duplicate_refund", 10_000, ("refund-2",), "customer"),
        Row("refund_too_high", 4_000, ("fare-1", *BOTH_REFUNDS), "customer"),
    )


def test_equal_refunds_that_reach_only_the_lower_due_are_not_a_duplicate() -> None:
    facts = compute_facts(
        make_case(fee=4_000, refunds=(refund(1, 8_000), refund(2, 8_000, LATER)), expected=16_000)
    )
    assert listed(facts) == rows(
        Row("refund_too_low", 4_000, BOTH_REFUNDS, "customer"),
        Row("fee_retained_correctly", 0, ("fare-1", *BOTH_REFUNDS)),
    )


@pytest.mark.parametrize(
    ("settled", "as_of", "expected"),
    [
        pytest.param(0, DUE, [PENDING], id="nothing-on-the-last-day"),
        pytest.param(0, DUE + timedelta(days=1), [20_000], id="nothing-one-day-late"),
        pytest.param(12_500, IN_WINDOW, [PENDING, 7_500], id="part-inside-the-window"),
        pytest.param(12_500, DUE, [PENDING, 7_500], id="part-on-the-last-day"),
        pytest.param(12_500, AS_OF, [7_500], id="part-after-the-window"),
        pytest.param(19_999, AS_OF, [1], id="one-cent-short"),
        pytest.param(20_000, IN_WINDOW, [], id="settled-inside-the-window"),
        pytest.param(20_001, AS_OF, [], id="one-cent-over"),
    ],
)
def test_settlement(settled: int, as_of: date, expected: list[Row | int]) -> None:
    facts = compute_facts(make_case(settled=settled, as_of=as_of))
    assert listed(facts) == rows(
        *(
            Row("airline_short_settlement", item, ("settlement-1",), "airline")
            if isinstance(item, int)
            else item
            for item in expected
        )
    )


def test_wrong_booking_does_not_need_an_overpayment() -> None:
    facts = compute_facts(make_case(linked_bookings=(linked(2, 20_000),)))
    assert listed(facts) == rows(
        Row("posted_to_wrong_booking", 20_000, ("refund-1",), None, "booking-2")
    )


@pytest.mark.parametrize("owed", [0, 19_999, 20_001])
def test_wrong_booking_needs_the_exact_amount(owed: int) -> None:
    assert listed(compute_facts(make_case(linked_bookings=(linked(2, owed),)))) == rows()


def test_wrong_booking_lists_each_booking_that_fits() -> None:
    bookings = (linked(2, 20_000), linked(3, 7_000), linked(4, 20_000))
    facts = compute_facts(make_case(linked_bookings=bookings))
    assert listed(facts) == rows(
        Row("posted_to_wrong_booking", 20_000, ("refund-1",), None, "booking-2"),
        Row("posted_to_wrong_booking", 20_000, ("refund-1",), None, "booking-4"),
    )


def test_wrong_booking_moves_only_the_refund_that_fits() -> None:
    refunds = (refund(1, 20_000), refund(2, 7_000, LATER))
    facts = compute_facts(make_case(refunds=refunds, linked_bookings=(linked(2, 7_000),)))
    assert listed(facts) == rows(
        Row("refund_too_high", 7_000, BOTH_REFUNDS, "customer"),
        Row("posted_to_wrong_booking", 7_000, ("refund-2",), None, "booking-2"),
    )


DISPUTED = ("chargeback-1", "payment-1", "refund-1")


@pytest.mark.parametrize("charged_back", [1, 5_000, 20_000])
def test_chargeback_after_a_full_refund(charged_back: int) -> None:
    facts = compute_facts(make_case(chargebacks=(chargeback(1, charged_back),)))
    assert listed(facts) == rows(Row("chargeback_and_refund", charged_back, DISPUTED, "bank"))


def test_only_the_refunded_part_of_a_chargeback_is_disputed() -> None:
    facts = compute_facts(
        make_case(refunds=(refund(1, 12_000),), chargebacks=(chargeback(1, 20_000),))
    )
    assert listed(facts) == rows(Row("chargeback_and_refund", 12_000, DISPUTED, "bank"))


def test_money_already_charged_back_is_not_paid_again() -> None:
    facts = compute_facts(
        make_case(refunds=(refund(1, 10_000),), chargebacks=(chargeback(1, 4_000),))
    )
    assert listed(facts) == rows(
        Row("refund_too_low", 6_000, DISPUTED, "customer"),
        Row("chargeback_and_refund", 4_000, DISPUTED, "bank"),
    )


def test_chargeback_of_a_retained_fee() -> None:
    facts = compute_facts(
        make_case(fee=4_000, refunds=(refund(1, 16_000),), chargebacks=(chargeback(1, 4_000),))
    )
    assert listed(facts) == rows(
        Row("fee_retained_correctly", 0, WITH_FARE),
        Row("chargeback_and_refund", 4_000, DISPUTED, "bank"),
    )


def test_chargeback_without_a_refund_has_nothing_to_dispute() -> None:
    facts = compute_facts(make_case(refunds=(), chargebacks=(chargeback(1, 20_000),)))
    assert listed(facts) == rows()


def test_chargeback_does_not_raise_what_is_recovered_from_the_customer() -> None:
    facts = compute_facts(
        make_case(refunds=(refund(1, 20_500),), chargebacks=(chargeback(1, 3_000),))
    )
    assert listed(facts) == rows(
        Row("refund_too_high", 500, PLAIN, "customer"),
        Row("chargeback_and_refund", 3_000, DISPUTED, "bank"),
    )


def test_several_chargebacks_make_one_candidate() -> None:
    facts = compute_facts(make_case(chargebacks=(chargeback(1, 5_000), chargeback(2, 7_000))))
    assert listed(facts) == rows(
        Row(
            "chargeback_and_refund",
            12_000,
            ("chargeback-1", "chargeback-2", "payment-1", "refund-1"),
            "bank",
        )
    )
