"""The cases of the T13 tests, and what both models answer about each of them.

The test process and the worker process both import this module, so a case's name is all they need
to share. A request is traced back to its case by the booking ID in it.
"""

from dataclasses import dataclass
from datetime import date
from typing import Literal

from recon.domain import CorrectionType, Note
from recon.facts import (
    Booking,
    FareRules,
    LinkedBooking,
    Payment,
    Refund,
    RefundCase,
    Settlement,
    compute_facts,
)

Shape = Literal["short", "clear"]

MARKER = "PLANTED-7f3a"  # in every free text; it may reach no client (AC-42)
EXPLANATION = f"The airline cancelled the flight, so no fee may be kept. {MARKER}"


@dataclass(frozen=True)
class Script:
    """One case, and how the models behave on it."""

    shape: Shape = "short"
    choice: CorrectionType = "refund_too_low"  # both systems'
    sure: bool = True  # otherwise System 2 is asked
    support: float = 0.97  # the check's answers
    claim: float = 0.95
    hold: bool = False  # System 2 answers once the file `release` exists


SCRIPTS: dict[str, Script] = {
    "clear": Script("clear"),
    "asked": Script(sure=False),
    "asked-too": Script(sure=False),
    "held": Script(sure=False, hold=True),
}


def script(name: str) -> Script:
    """How a case goes. Names without a script are short refunds that Jev is sure about."""
    return SCRIPTS.get(name, Script())


def make_case(name: str) -> RefundCase:
    """The case of that name, with the marker wherever a person could have written something."""
    paid, fee, refunded, settled = {
        "short": (20_000, 4_000, 16_000, 16_000),
        "clear": (20_000, 0, 20_000, 20_000),
    }[script(name).shape]
    return RefundCase(
        id=f"case-{name}",
        as_of=date(2026, 5, 10),
        booking=Booking(id=f"booking-{name}", cancelled_on=date(2026, 4, 1), reference_text=MARKER),
        payment=Payment(
            id=f"payment-{name}",
            amount_cents=paid,
            paid_on=date(2026, 3, 1),
            reference_text=MARKER,
        ),
        fare_rules=FareRules(id=f"fare-{name}", cancellation_fee_cents=fee, reference_text=MARKER),
        refunds=(
            Refund(
                id=f"refund-{name}",
                amount_cents=refunded,
                refunded_on=date(2026, 4, 7),
                reference_text=f"Paid out for {name}. {MARKER}",
            ),
        ),
        settlement=Settlement(
            id=f"settlement-{name}",
            expected_cents=refunded,
            settled_cents=settled,
            settled_on=date(2026, 4, 20) if settled else None,
            due_on=date(2026, 5, 20),
            reference_text=MARKER,
        ),
        linked_bookings=(
            LinkedBooking(id=f"linked-{name}", refund_outstanding_cents=0, reference_text=MARKER),
        ),
        notes=(Note(id=f"note-{name}", text=f"The airline cancelled the flight. {MARKER}"),),
    )


def record_ids(name: str) -> list[str]:
    """The IDs of a case's records, in the order of `RefundCase`."""
    kinds = ("booking", "payment", "fare", "refund", "settlement", "linked")
    return [f"{kind}-{name}" for kind in kinds]


def candidate(name: str, kind: CorrectionType = "refund_too_low") -> dict[str, object]:
    """The candidate of that type that the models choose, as JSON."""
    found = compute_facts(make_case(name)).candidates
    return next(one for one in found if one.type == kind).model_dump(mode="json")
