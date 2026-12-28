"""The cases of the T12 tests, and what both models answer about each of them.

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
    Payment,
    Refund,
    RefundCase,
    Settlement,
    compute_facts,
)

Shape = Literal["short", "pending", "high", "clear"]

EXPLANATION = "The airline cancelled <b>the flight</b>, so no fee may be kept."
MARKUP = '<script>alert(1)</script><img src=x onerror=alert(2)> & "quoted" C:\\old\\note \'\u2028'
SHORT_CENTS = 4_000  # what is missing in a `short` case


@dataclass(frozen=True)
class Script:
    """One case, and how the models behave on it."""

    shape: Shape = "short"
    choice: CorrectionType = "refund_too_low"  # both systems'
    sure: bool = True  # otherwise System 2 is asked
    support: float = 0.97  # the check's answers
    claim: float = 0.95
    hold: bool = False  # System 2 answers once the file `release` exists
    note: str = "The airline cancelled the flight."


SCRIPTS: dict[str, Script] = {
    "clear": Script("clear"),
    "high": Script("high"),
    "spot": Script("pending", "settlement_pending"),
    "held": Script(sure=False, hold=True),
    "failing": Script(sure=False, support=0.1, claim=0.15),
    "markup": Script(note=MARKUP),
}


def script(name: str) -> Script:
    """How a case goes. Names without a script are short refunds that Jev is sure about."""
    return SCRIPTS.get(name, Script())


def make_case(name: str) -> RefundCase:
    """The case of that name."""
    paid, fee, refunded, settled = {
        "short": (20_000, 4_000, 16_000, 16_000),
        "high": (200_000, 60_000, 130_000, 130_000),  # two dues, so two amounts too low
        "pending": (20_000, 0, 20_000, 0),
        "clear": (20_000, 0, 20_000, 20_000),
    }[script(name).shape]
    return RefundCase(
        id=f"case-{name}",
        as_of=date(2026, 5, 10),
        booking=Booking(id=f"booking-{name}", cancelled_on=date(2026, 4, 1)),
        payment=Payment(id=f"payment-{name}", amount_cents=paid, paid_on=date(2026, 3, 1)),
        fare_rules=FareRules(id=f"fare-{name}", cancellation_fee_cents=fee),
        refunds=(
            Refund(
                id=f"refund-{name}",
                amount_cents=refunded,
                refunded_on=date(2026, 4, 7),
                reference_text=f"Paid out for {name}.",
            ),
        ),
        settlement=Settlement(
            id=f"settlement-{name}",
            expected_cents=refunded,
            settled_cents=settled,
            settled_on=date(2026, 4, 20) if settled else None,
            due_on=date(2026, 5, 20),
        ),
        notes=(Note(id=f"note-{name}", text=script(name).note),),
    )


def candidate_ids(name: str, kind: CorrectionType) -> list[str]:
    """The IDs of a case's candidates of that type. The models choose the first."""
    return [c.id for c in compute_facts(make_case(name)).candidates if c.type == kind]


def candidate_id(name: str, kind: CorrectionType) -> str:
    """The candidate of that type that the models choose."""
    return candidate_ids(name, kind)[0]
