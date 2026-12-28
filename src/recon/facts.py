"""Synthetic case records and the facts that code computes from them.

`compute_facts` is pure: its result depends on the case alone, and "today" is `case.as_of`.
Notes and reference text are never read here.
"""

import hashlib
import json
from collections.abc import Iterable, Iterator
from datetime import date
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, StrictInt, model_validator

from recon.domain import Candidate, CorrectionType, Facts, Note

Cents = Annotated[StrictInt, Field(ge=0)]
Movement = Annotated[StrictInt, Field(gt=0)]


class _Model(BaseModel):
    """Base of the input models: immutable, and unknown fields are errors."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class _Record(_Model):
    """Base of the records: an ID and untrusted free text that only a tool returns."""

    id: str
    reference_text: str = ""


class Booking(_Record):
    """The cancelled booking."""

    cancelled_on: date


class Payment(_Record):
    """What the customer paid."""

    amount_cents: Movement
    paid_on: date


class FareRules(_Record):
    """What may be kept if the customer cancelled; nothing if the airline did."""

    cancellation_fee_cents: Cents


class Refund(_Record):
    """One refund paid out."""

    amount_cents: Movement
    refunded_on: date


class Settlement(_Record):
    """What the airline confirmed it will return, and what has arrived."""

    expected_cents: Cents
    settled_cents: Cents
    settled_on: date | None
    due_on: date

    @model_validator(mode="after")
    def _amount_and_date_together(self) -> Self:
        """Require `settled_on` exactly when something has settled."""
        if (self.settled_cents > 0) != (self.settled_on is not None):
            raise ValueError("settled_on is set exactly when settled_cents is over 0")
        return self


class Chargeback(_Record):
    """One chargeback against the case's payment."""

    amount_cents: Movement
    opened_on: date


class LinkedBooking(_Record):
    """A related booking whose customer may still be owed money."""

    refund_outstanding_cents: Cents


class RefundCase(_Model):
    """Every record and note of one case, as seen on `as_of`."""

    id: str
    as_of: date
    booking: Booking
    payment: Payment
    fare_rules: FareRules
    refunds: tuple[Refund, ...] = ()
    settlement: Settlement
    chargebacks: tuple[Chargeback, ...] = ()
    linked_bookings: tuple[LinkedBooking, ...] = ()
    notes: tuple[Note, ...] = ()

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        """Reject repeated IDs, impossible amounts and events after `as_of`."""
        records: list[_Record | Note] = [
            self.booking,
            self.payment,
            self.fare_rules,
            *self.refunds,
            self.settlement,
            *self.chargebacks,
            *self.linked_bookings,
            *self.notes,
        ]
        seen: set[str] = set()
        for record in records:
            if record.id in seen:
                raise ValueError(f"repeated ID: {record.id}")
            seen.add(record.id)

        if self.fare_rules.cancellation_fee_cents > self.payment.amount_cents:
            raise ValueError("cancellation_fee_cents is greater than the payment")
        if sum(c.amount_cents for c in self.chargebacks) > self.payment.amount_cents:
            raise ValueError("chargebacks add up to more than the payment")

        events: list[tuple[str, date | None]] = [
            ("cancelled_on", self.booking.cancelled_on),
            ("paid_on", self.payment.paid_on),
            ("settled_on", self.settlement.settled_on),
            *(("refunded_on", r.refunded_on) for r in self.refunds),
            *(("opened_on", c.opened_on) for c in self.chargebacks),
        ]
        for field, day in events:
            if day is not None and day > self.as_of:
                raise ValueError(f"{field} is later than as_of")
        return self


def compute_facts(case: RefundCase) -> Facts:
    """Differences, day counts, feasible candidates and what code may close by itself."""
    differences = _differences(case)
    candidates = tuple(sorted(_candidates(case), key=lambda c: c.id))
    others = [c for c in candidates if c.type != "insufficient_evidence"]

    clear_match = not others and not any(differences.values())
    # Waiting for the airline: its own shortfall is the only difference there may be.
    only_waiting = case.settlement.settled_cents == 0 and not any(
        cents for key, cents in differences.items() if key != "settled_minus_expected"
    )
    supported: frozenset[str] = frozenset()
    if only_waiting and [c.type for c in others] == ["settlement_pending"]:
        supported = frozenset({others[0].id})

    amounts = [c.amount_cents for c in candidates] + [abs(v) for v in differences.values()]
    return Facts(
        case_id=case.id,
        differences=differences,
        day_counts=_day_counts(case),
        candidates=candidates,
        amount_at_stake_cents=max(amounts),
        clear_match=clear_match,
        supported_no_action=supported,
    )


def _differences(case: RefundCase) -> dict[str, int]:
    """The signed differences in cents between what the records say."""
    payment = case.payment.amount_cents
    refunded = sum(r.amount_cents for r in case.refunds)
    settlement = case.settlement
    return {
        "refund_minus_payment": refunded - payment,
        "refund_minus_due_after_fee": refunded - (payment - case.fare_rules.cancellation_fee_cents),
        "charged_back": sum(c.amount_cents for c in case.chargebacks),
        "settled_minus_expected": settlement.settled_cents - settlement.expected_cents,
        "refund_minus_expected_settlement": refunded - settlement.expected_cents,
    }


def _day_counts(case: RefundCase) -> dict[str, int]:
    """Days from the first date to the second, for each pair whose dates both exist."""
    cancelled = case.booking.cancelled_on
    refunded = sorted(r.refunded_on for r in case.refunds)
    settlement = case.settlement
    counts: dict[str, int] = {}
    if refunded:
        counts["cancellation_to_first_refund"] = (refunded[0] - cancelled).days
    if len(refunded) >= 2:
        counts["first_to_last_refund"] = (refunded[-1] - refunded[0]).days
    if settlement.settled_on is not None:
        counts["cancellation_to_settlement"] = (settlement.settled_on - cancelled).days
    if refunded and case.chargebacks:
        opened = min(c.opened_on for c in case.chargebacks)
        counts["first_refund_to_first_chargeback"] = (opened - refunded[0]).days
    counts["as_of_to_settlement_due"] = (settlement.due_on - case.as_of).days
    return counts


def _candidates(case: RefundCase) -> Iterator[Candidate]:
    """Every feasible candidate, type by type, in the order of the INTERFACE table."""
    payment = case.payment.amount_cents
    fee = case.fare_rules.cancellation_fee_cents
    refunds = case.refunds
    refunded = sum(r.amount_cents for r in refunds)
    charged_back = sum(c.amount_cents for c in case.chargebacks)
    settlement = case.settlement
    outstanding = settlement.expected_cents - settlement.settled_cents

    payment_id = case.payment.id
    fare_id = case.fare_rules.id
    refund_ids = [r.id for r in refunds]
    chargeback_ids = [c.id for c in case.chargebacks]

    # Records do not say which due is right: full due, and due after fee when there is a fee.
    dues: list[tuple[int, list[str]]] = [(payment, [])]
    if fee > 0:
        dues.append((payment - fee, [fare_id]))

    def candidate(
        kind: CorrectionType,
        amount: int = 0,
        records: Iterable[str] = (),
        counterparty: str | None = None,
        target: str | None = None,
    ) -> Candidate:
        """A candidate with sorted record IDs and the ID derived from them."""
        record_ids = tuple(sorted(records))
        return Candidate(
            id=_candidate_id(case.id, kind, record_ids, target),
            type=kind,
            record_ids=record_ids,
            amount_cents=amount,
            counterparty=counterparty,
            target_record_id=target,
        )

    # settlement_pending
    if outstanding > 0 and case.as_of <= settlement.due_on:
        yield candidate("settlement_pending", records=[settlement.id])

    # fee_retained_correctly
    if fee > 0 and refunded == payment - fee:
        yield candidate("fee_retained_correctly", records=[payment_id, fare_id, *refund_ids])

    # duplicate_refund: the same amount as another refund on the same or an earlier day.
    if refunded > payment - fee:
        for refund in refunds:
            if any(
                other.id != refund.id
                and other.amount_cents == refund.amount_cents
                and other.refunded_on <= refund.refunded_on
                for other in refunds
            ):
                yield candidate("duplicate_refund", refund.amount_cents, [refund.id], "customer")

    for due, fare_ids in dues:
        # refund_too_low: money charged back counts as returned, so nobody is paid twice.
        short = due - refunded - charged_back
        if short > 0:
            records = [payment_id, *refund_ids, *chargeback_ids, *fare_ids]
            yield candidate("refund_too_low", short, records, "customer")

        # refund_too_high
        if refunded - due > 0:
            records = [payment_id, *refund_ids, *fare_ids]
            yield candidate("refund_too_high", refunded - due, records, "customer")

    # airline_short_settlement
    if outstanding > 0 and (case.as_of > settlement.due_on or settlement.settled_cents > 0):
        yield candidate("airline_short_settlement", outstanding, [settlement.id], "airline")

    # posted_to_wrong_booking: one for each refund and linked booking that fit.
    for refund in refunds:
        for linked in case.linked_bookings:
            if refund.amount_cents == linked.refund_outstanding_cents:
                yield candidate(
                    "posted_to_wrong_booking",
                    refund.amount_cents,
                    [refund.id],
                    target=linked.id,
                )

    # chargeback_and_refund
    if refunded > 0 and charged_back > 0:
        records = [payment_id, *refund_ids, *chargeback_ids]
        yield candidate("chargeback_and_refund", min(refunded, charged_back), records, "bank")

    # insufficient_evidence
    yield candidate("insufficient_evidence")


def _candidate_id(
    case_id: str, kind: CorrectionType, record_ids: tuple[str, ...], target: str | None
) -> str:
    """Opaque ID that is the same in every process for the same candidate."""
    # JSON keeps the parts apart, whatever characters they hold.
    parts = json.dumps([case_id, kind, record_ids, target])
    return "c-" + hashlib.sha256(parts.encode("ascii")).hexdigest()[:12]
