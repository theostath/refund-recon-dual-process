"""The three first cases at the end of section 9."""

from datetime import date

from t03_support import Row, linked, listed, make_case, refund, rows

from recon.facts import RefundCase, compute_facts

AIRLINE_CANCELLED = "The airline cancelled the flight on the morning of departure."
CHANGED_MIND = "Customer rang to say they changed their mind about travelling."
COMPANION = "The second payment out is for the companion, who claimed on their own booking."


def forty_euros_short(note: str) -> RefundCase:
    """€200 paid, €160 refunded, and the fare allows a €40 fee."""
    return make_case(
        fee=4_000, refunds=(refund(1, 16_000),), expected=16_000, settled=16_000, notes=(note,)
    )


FORTY_SHORT_ROWS = rows(
    Row("refund_too_low", 4_000, ("payment-1", "refund-1"), "customer"),
    Row("fee_retained_correctly", 0, ("fare-1", "payment-1", "refund-1")),
)


def test_forty_short_and_the_airline_cancelled_offers_refund_too_low() -> None:
    facts = compute_facts(forty_euros_short(AIRLINE_CANCELLED))
    assert listed(facts) == FORTY_SHORT_ROWS
    assert facts.amount_at_stake_cents == 4_000
    assert not facts.clear_match
    assert facts.supported_no_action == frozenset()


def test_forty_short_and_the_customer_changed_their_mind_offers_fee_retained() -> None:
    facts = compute_facts(forty_euros_short(CHANGED_MIND))
    assert listed(facts) == FORTY_SHORT_ROWS
    assert facts == compute_facts(forty_euros_short(AIRLINE_CANCELLED))


def test_companions_own_claim_offers_more_than_a_duplicate() -> None:
    case = make_case(
        payment=16_000,
        refunds=(refund(1, 16_000), refund(2, 16_000, date(2026, 4, 8))),
        expected=16_000,
        linked_bookings=(linked(2, 16_000),),
        notes=(COMPANION,),
    )
    facts = compute_facts(case)
    assert listed(facts) == rows(
        Row("duplicate_refund", 16_000, ("refund-2",), "customer"),
        Row("refund_too_high", 16_000, ("payment-1", "refund-1", "refund-2"), "customer"),
        Row("posted_to_wrong_booking", 16_000, ("refund-1",), None, "booking-2"),
        Row("posted_to_wrong_booking", 16_000, ("refund-2",), None, "booking-2"),
    )
    assert facts.amount_at_stake_cents == 16_000
    assert not facts.clear_match
    assert facts.supported_no_action == frozenset()
