"""When code may close a case: clear matches and supported no-action candidates."""

from datetime import date, timedelta

import pytest
from t03_support import DUE, IN_WINDOW, chargeback, linked, listed, make_case, refund, rows

from recon.domain import NO_ACTION_TYPES
from recon.facts import RefundCase, compute_facts

PENDING = "settlement_pending"
FEE_KEPT = "fee_retained_correctly"


@pytest.mark.parametrize(
    "case",
    [
        pytest.param(make_case(), id="one-refund"),
        pytest.param(
            make_case(refunds=(refund(1, 12_000), refund(2, 8_000))), id="refund-in-two-parts"
        ),
        pytest.param(
            make_case(refunds=(refund(1, 10_000), refund(2, 10_000))), id="refund-in-equal-halves"
        ),
        pytest.param(make_case(linked_bookings=(linked(2, 5_000),)), id="unrelated-linked-booking"),
        pytest.param(make_case(as_of=IN_WINDOW), id="settled-early"),
        pytest.param(
            make_case(payment=80_000, refunds=(refund(1, 80_000),), expected=80_000), id="large"
        ),
    ],
)
def test_clear_match_leaves_nothing_for_a_model(case: RefundCase) -> None:
    facts = compute_facts(case)
    assert facts.clear_match
    assert listed(facts) == rows()
    assert facts.amount_at_stake_cents == 0
    assert facts.supported_no_action == frozenset()


@pytest.mark.parametrize("as_of", [IN_WINDOW, DUE])
def test_waiting_for_the_airline_inside_its_window_is_supported(as_of: date) -> None:
    facts = compute_facts(make_case(settled=0, as_of=as_of))
    (pending,) = (c.id for c in facts.candidates if c.type == PENDING)
    assert facts.supported_no_action == {pending}
    assert not facts.clear_match


# Each case differs from a supported or clear one in one respect. `offered` lists the no-action
# candidates that are feasible and still must not be supported.
@pytest.mark.parametrize(
    ("case", "offered"),
    [
        pytest.param(make_case(settled=0, as_of=DUE + timedelta(days=1)), set(), id="one-day-late"),
        pytest.param(make_case(settled=19_999, as_of=IN_WINDOW), {PENDING}, id="part-settled"),
        pytest.param(
            make_case(settled=0, as_of=IN_WINDOW, refunds=(refund(1, 19_999),)),
            {PENDING},
            id="refund-one-cent-low",
        ),
        pytest.param(
            make_case(settled=0, as_of=IN_WINDOW, refunds=(refund(1, 20_001),)),
            {PENDING},
            id="refund-one-cent-high",
        ),
        pytest.param(
            make_case(settled=0, as_of=IN_WINDOW, fee=1),
            {PENDING},
            id="fee-perhaps-refunded-by-mistake",
        ),
        pytest.param(
            make_case(
                settled=0,
                as_of=IN_WINDOW,
                fee=4_000,
                refunds=(refund(1, 16_000),),
                expected=16_000,
            ),
            {PENDING, FEE_KEPT},
            id="fee-kept-while-waiting",
        ),
        pytest.param(
            make_case(fee=4_000, refunds=(refund(1, 16_000),), expected=16_000),
            {FEE_KEPT},
            id="fee-kept",
        ),
        pytest.param(
            make_case(fee=20_000, refunds=(), expected=0, chargebacks=(chargeback(1, 20_000),)),
            {FEE_KEPT},
            id="kept-fare-charged-back-without-a-money-candidate",
        ),
        pytest.param(
            make_case(settled=0, as_of=IN_WINDOW, chargebacks=(chargeback(1, 1),)),
            {PENDING},
            id="one-cent-charged-back",
        ),
        pytest.param(
            make_case(settled=0, as_of=IN_WINDOW, refunds=(), chargebacks=(chargeback(1, 20_000),)),
            {PENDING},
            id="charged-back-instead-of-refunded",
        ),
        pytest.param(
            make_case(settled=0, as_of=IN_WINDOW, linked_bookings=(linked(2, 20_000),)),
            {PENDING},
            id="refund-fits-a-linked-booking",
        ),
        pytest.param(
            make_case(settled=0, as_of=IN_WINDOW, refunds=(refund(1, 20_000), refund(2, 20_000))),
            {PENDING},
            id="refunded-twice",
        ),
        pytest.param(
            make_case(settled=0, as_of=IN_WINDOW, expected=19_999),
            {PENDING},
            id="airline-returns-less-than-refunded",
        ),
        pytest.param(
            make_case(settled=0, as_of=IN_WINDOW, expected=20_001),
            {PENDING},
            id="airline-returns-more-than-refunded",
        ),
        pytest.param(make_case(settled=20_001), set(), id="over-settled"),
        pytest.param(make_case(expected=19_999), set(), id="settled-less-than-refunded"),
    ],
)
def test_neither_clear_nor_supported(case: RefundCase, offered: set[str]) -> None:
    facts = compute_facts(case)
    assert {c.type for c in facts.candidates if c.type in NO_ACTION_TYPES} == offered
    assert facts.supported_no_action == frozenset()
    assert not facts.clear_match
    assert facts.amount_at_stake_cents > 0
