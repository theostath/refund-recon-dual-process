"""Differences, day counts and the amount at stake."""

from datetime import date

import pytest
from t03_support import CANCELLED, IN_WINDOW, chargeback, linked, make_case, refund

from recon.facts import RefundCase, compute_facts


def differences(
    payment: int = 0,
    after_fee: int = 0,
    charged_back: int = 0,
    settled: int = 0,
    expected_settlement: int = 0,
) -> dict[str, int]:
    """All five differences; those not given are 0."""
    return {
        "refund_minus_payment": payment,
        "refund_minus_due_after_fee": after_fee,
        "charged_back": charged_back,
        "settled_minus_expected": settled,
        "refund_minus_expected_settlement": expected_settlement,
    }


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        pytest.param(make_case(), differences(), id="clear"),
        pytest.param(
            make_case(fee=4_000, refunds=(refund(1, 16_000),), expected=16_000),
            differences(payment=-4_000),
            id="fee-kept",
        ),
        pytest.param(
            make_case(fee=4_000, refunds=(refund(1, 15_000),), expected=16_000, settled=16_500),
            differences(payment=-5_000, after_fee=-1_000, settled=500, expected_settlement=-1_000),
            id="each-sign",
        ),
        pytest.param(
            make_case(
                refunds=(refund(1, 20_000), refund(2, 1_500)),
                settled=0,
                chargebacks=(chargeback(1, 700), chargeback(2, 300)),
            ),
            differences(1_500, 1_500, 1_000, -20_000, 1_500),
            id="sums",
        ),
    ],
)
def test_differences_are_signed(case: RefundCase, expected: dict[str, int]) -> None:
    assert compute_facts(case).differences == expected


def test_day_counts_without_refund_settlement_or_chargeback() -> None:
    facts = compute_facts(make_case(refunds=(), settled=0))
    assert facts.day_counts == {"as_of_to_settlement_due": -9}


def test_day_counts_of_a_clear_case() -> None:
    assert compute_facts(make_case()).day_counts == {
        "cancellation_to_first_refund": 4,
        "cancellation_to_settlement": 19,
        "as_of_to_settlement_due": -9,
    }


def test_day_counts_use_the_earliest_and_latest_dates() -> None:
    case = make_case(
        as_of=IN_WINDOW,
        refunds=(
            refund(1, 5_000, date(2026, 4, 12)),
            refund(2, 5_000, date(2026, 4, 3)),
            refund(3, 10_000, date(2026, 4, 7)),
        ),
        chargebacks=(
            chargeback(1, 100, date(2026, 4, 21)),
            chargeback(2, 100, date(2026, 4, 18)),
        ),
    )
    assert compute_facts(case).day_counts == {
        "cancellation_to_first_refund": 2,
        "first_to_last_refund": 9,
        "cancellation_to_settlement": 19,
        "first_refund_to_first_chargeback": 15,
        "as_of_to_settlement_due": 6,
    }


def test_same_day_counts_as_zero_and_an_earlier_day_as_negative() -> None:
    case = make_case(
        refunds=(refund(1, 10_000, CANCELLED), refund(2, 10_000, CANCELLED)),
        chargebacks=(chargeback(1, 100, date(2026, 3, 30)),),
    )
    counts = compute_facts(case).day_counts
    assert counts["cancellation_to_first_refund"] == 0
    assert counts["first_to_last_refund"] == 0
    assert counts["first_refund_to_first_chargeback"] == -2


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        pytest.param(make_case(), 0, id="clear"),
        pytest.param(
            make_case(payment=60_000, refunds=(refund(1, 10_000),), expected=10_000),
            50_000,
            id="correction-of-500-euros",
        ),
        pytest.param(
            make_case(payment=60_000, refunds=(refund(1, 10_001),), expected=10_001),
            49_999,
            id="correction-one-cent-less",
        ),
        pytest.param(
            make_case(
                payment=50_000,
                refunds=(refund(1, 50_000),),
                expected=50_000,
                settled=0,
                as_of=IN_WINDOW,
            ),
            50_000,
            id="pending-500-euros",
        ),
        pytest.param(
            make_case(
                payment=49_999,
                refunds=(refund(1, 49_999),),
                expected=49_999,
                settled=0,
                as_of=IN_WINDOW,
            ),
            49_999,
            id="pending-one-cent-less",
        ),
        pytest.param(make_case(linked_bookings=(linked(2, 20_000),)), 20_000, id="candidate-only"),
        pytest.param(make_case(settled=20_001), 1, id="over-settled"),
        pytest.param(make_case(expected=15_000), 5_000, id="airline-returns-less"),
        pytest.param(
            make_case(refunds=(), expected=0, chargebacks=(chargeback(1, 20_000),)),
            20_000,
            id="charged-back-without-refund",
        ),
    ],
)
def test_amount_at_stake(case: RefundCase, expected: int) -> None:
    assert compute_facts(case).amount_at_stake_cents == expected
