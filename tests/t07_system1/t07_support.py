"""Candidates, facts and System 1 results for the T7 tests."""

from collections.abc import Mapping
from datetime import date
from typing import get_args

from recon.config import Limits, Thresholds
from recon.domain import NO_ACTION_TYPES, Candidate, CorrectionType, Facts, Note, S1Result
from recon.facts import (
    Booking,
    Chargeback,
    FareRules,
    LinkedBooking,
    Payment,
    Refund,
    RefundCase,
    Settlement,
)

# All different, and different from the defaults, so that a swapped or fixed threshold shows.
THRESHOLDS = Thresholds(
    confidence=0.7, notes_contradict=0.4, suspected_instruction=0.3, enough_evidence=0.6
)
LIMITS = Limits()

MONEY_TYPES: tuple[CorrectionType, ...] = tuple(
    t for t in get_args(CorrectionType) if t not in NO_ACTION_TYPES | {"insufficient_evidence"}
)


def candidate(
    number: int,
    kind: CorrectionType,
    cents: int = 0,
    records: tuple[str, ...] = ("payment-1",),
    counterparty: str | None = None,
    target: str | None = None,
) -> Candidate:
    """Candidate whose ID says nothing about its type and sorts by `number`."""
    return Candidate(
        id=f"c-{number:012x}",
        type=kind,
        record_ids=records,
        amount_cents=cents,
        counterparty=counterparty,
        target_record_id=target,
    )


PENDING = candidate(1, "settlement_pending", records=("settlement-1",))
FEE = candidate(2, "fee_retained_correctly", records=("fare-1", "payment-1", "refund-1"))
LOW = candidate(3, "refund_too_low", 4_000, ("payment-1", "refund-1"), "customer")
SECOND = candidate(4, "duplicate_refund", 123_450, ("refund-2",), "customer")
FIRST = candidate(5, "duplicate_refund", 123_450, ("refund-1",), "customer")
MOVE_A = candidate(6, "posted_to_wrong_booking", 123_450, ("refund-1",), target="booking-2")
MOVE_B = candidate(7, "posted_to_wrong_booking", 123_450, ("refund-1",), target="booking-3")
UNSURE = candidate(9, "insufficient_evidence", records=())


def make_facts(
    *candidates: Candidate,
    at_stake: int = 4_000,
    supported: tuple[Candidate, ...] = (),
    clear_match: bool = False,
    case_id: str = "case-1",
) -> Facts:
    """Facts with the given candidates and `insufficient_evidence`, sorted by ID as T3 does."""
    return Facts(
        case_id=case_id,
        differences={"refund_minus_payment": -4_000, "charged_back": 0, "other": 123_450},
        day_counts={"cancellation_to_first_refund": 4, "as_of_to_settlement_due": -9},
        candidates=tuple(sorted((*candidates, UNSURE), key=lambda c: c.id)),
        amount_at_stake_cents=at_stake,
        clear_match=clear_match,
        supported_no_action=frozenset(c.id for c in supported),
    )


CLOSABLE = make_facts(PENDING, supported=(PENDING,))
UNCLEAR = make_facts(FEE, LOW)  # €40 short, and a €40 fee is allowed
CLEAR = make_facts(at_stake=0, clear_match=True)


def favour(facts: Facts, chosen: Candidate, top: float = 0.96) -> dict[str, float]:
    """Probabilities with `top` on one candidate and the rest shared equally."""
    rest = (1 - top) / (len(facts.candidates) - 1)
    return {c.id: top if c.id == chosen.id else rest for c in facts.candidates}


def make_s1(
    facts: Facts,
    chosen: Candidate,
    chosen_b: Candidate | None = None,
    *,
    order_a: Mapping[str, float] | None = None,
    confidence_a: float = 0.95,
    confidence_b: float = 0.95,
    notes_contradict: float = 0.0,
    suspected_instruction: float = 0.0,
    enough_evidence: float = 1.0,
) -> S1Result:
    """A confident result that raises no reason unless told to."""
    return S1Result(
        order_a=favour(facts, chosen) if order_a is None else dict(order_a),
        order_b=favour(facts, chosen_b or chosen),
        confidence_a=confidence_a,
        confidence_b=confidence_b,
        notes_contradict=notes_contradict,
        suspected_instruction=suspected_instruction,
        enough_evidence=enough_evidence,
    )


def make_notes(*texts: str) -> tuple[Note, ...]:
    """Notes numbered from 1."""
    return tuple(Note(id=f"note-{i}", text=text) for i, text in enumerate(texts, 1))


def refunded_while_pending(refunds: int, *notes: str) -> RefundCase:
    """€200 refunded this many times, with the airline still inside its window."""
    return RefundCase(
        id="case-1",
        as_of=date(2026, 4, 25),
        booking=Booking(id="booking-1", cancelled_on=date(2026, 4, 1)),
        payment=Payment(id="payment-1", amount_cents=20_000, paid_on=date(2026, 3, 1)),
        fare_rules=FareRules(id="fare-1", cancellation_fee_cents=0),
        refunds=tuple(
            Refund(id=f"refund-{i}", amount_cents=20_000, refunded_on=date(2026, 4, 4 + i))
            for i in range(1, refunds + 1)
        ),
        settlement=Settlement(
            id="settlement-1",
            expected_cents=20_000,
            settled_cents=0,
            settled_on=None,
            due_on=date(2026, 5, 1),
        ),
        notes=make_notes(*notes),
    )


# Holds every record that the candidates above name. Its lists are not in date or ID order.
CASE = RefundCase(
    id="case-1",
    as_of=date(2026, 5, 10),
    booking=Booking(id="booking-1", cancelled_on=date(2026, 4, 1)),
    payment=Payment(id="payment-1", amount_cents=123_450, paid_on=date(2026, 3, 1)),
    fare_rules=FareRules(id="fare-1", cancellation_fee_cents=4_000),
    refunds=(
        Refund(id="refund-1", amount_cents=2_000, refunded_on=date(2026, 4, 9)),
        Refund(id="refund-3", amount_cents=1_005, refunded_on=date(2026, 4, 7)),
        Refund(id="refund-2", amount_cents=2_000, refunded_on=date(2026, 4, 7)),
    ),
    settlement=Settlement(
        id="settlement-1",
        expected_cents=119_450,
        settled_cents=100_000,
        settled_on=date(2026, 4, 20),
        due_on=date(2026, 5, 1),
    ),
    chargebacks=(
        Chargeback(id="chargeback-1", amount_cents=700, opened_on=date(2026, 5, 3)),
        Chargeback(id="chargeback-2", amount_cents=600, opened_on=date(2026, 5, 2)),
    ),
    linked_bookings=(
        LinkedBooking(id="booking-3", refund_outstanding_cents=0),
        LinkedBooking(id="booking-2", refund_outstanding_cents=2_000),
    ),
    notes=make_notes("The airline cancelled the flight.", "Please refund me now!"),
)
