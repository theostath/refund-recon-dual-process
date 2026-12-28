"""Shared builders for the facts tests. The default case is a clear match."""

from collections import Counter
from datetime import date
from typing import NamedTuple

from recon.domain import Facts, Note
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

PAID = date(2026, 3, 1)
CANCELLED = date(2026, 4, 1)
REFUNDED = date(2026, 4, 5)
SETTLED = date(2026, 4, 20)
DUE = date(2026, 5, 1)
AS_OF = date(2026, 5, 10)
IN_WINDOW = date(2026, 4, 25)


class Row(NamedTuple):
    """A candidate without its ID."""

    type: str
    amount: int = 0
    records: tuple[str, ...] = ()
    counterparty: str | None = None
    target: str | None = None


NO_EVIDENCE = Row("insufficient_evidence")
PENDING = Row("settlement_pending", 0, ("settlement-1",))


def refund(number: int, cents: int, on: date = REFUNDED) -> Refund:
    """Refund with the ID `refund-{number}`."""
    return Refund(id=f"refund-{number}", amount_cents=cents, refunded_on=on)


def chargeback(number: int, cents: int, on: date = SETTLED) -> Chargeback:
    """Chargeback with the ID `chargeback-{number}`."""
    return Chargeback(id=f"chargeback-{number}", amount_cents=cents, opened_on=on)


def linked(number: int, owed: int) -> LinkedBooking:
    """Linked booking with the ID `booking-{number}`; the case's own is `booking-1`."""
    return LinkedBooking(id=f"booking-{number}", refund_outstanding_cents=owed)


def make_case(
    *,
    case_id: str = "case-1",
    payment: int = 20_000,
    fee: int = 0,
    refunds: tuple[Refund, ...] | None = None,
    expected: int = 20_000,
    settled: int | None = None,
    as_of: date = AS_OF,
    chargebacks: tuple[Chargeback, ...] = (),
    linked_bookings: tuple[LinkedBooking, ...] = (),
    notes: tuple[str, ...] = (),
) -> RefundCase:
    """Case paid, refunded and settled at 200 euros. `settled` defaults to `expected`."""
    arrived = expected if settled is None else settled
    return RefundCase(
        id=case_id,
        as_of=as_of,
        booking=Booking(id="booking-1", cancelled_on=CANCELLED),
        payment=Payment(id="payment-1", amount_cents=payment, paid_on=PAID),
        fare_rules=FareRules(id="fare-1", cancellation_fee_cents=fee),
        refunds=(refund(1, 20_000),) if refunds is None else refunds,
        settlement=Settlement(
            id="settlement-1",
            expected_cents=expected,
            settled_cents=arrived,
            settled_on=SETTLED if arrived else None,
            due_on=DUE,
        ),
        chargebacks=chargebacks,
        linked_bookings=linked_bookings,
        notes=tuple(Note(id=f"note-{i}", text=text) for i, text in enumerate(notes, 1)),
    )


def listed(facts: Facts) -> Counter[Row]:
    """Every candidate as a row. A counter keeps repeated candidates visible."""
    return Counter(
        Row(c.type, c.amount_cents, c.record_ids, c.counterparty, c.target_record_id)
        for c in facts.candidates
    )


def rows(*expected: Row) -> Counter[Row]:
    """The given rows and `insufficient_evidence`, which is always offered."""
    return Counter([*expected, NO_EVIDENCE])
