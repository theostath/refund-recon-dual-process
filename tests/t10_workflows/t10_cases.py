"""The cases of the T10 tests, and what both models answer about each of them.

The test process and the worker process both import this module, so a case's name is all they need
to share. A request is traced back to its case by the booking ID in it.
"""

from dataclasses import dataclass, field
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
# What a request gets instead of its answer. `hold` waits for a file, `hold-503` fails after that,
# and `slow` passes the time limit.
Trouble = Literal["503", "400", "offline", "slow", "hold", "hold-503"]
Purpose = Literal["system1", "system2", "screen", "check"]

NOTE_MARKER = "NOTE-MARKER the airline cancelled the flight"
TEXT_MARKER = "REFERENCE-MARKER"
HOSTILE = "HOSTILE-MARKER"
EXPLANATION = "EXPLANATION-MARKER"


@dataclass(frozen=True)
class Use:
    """System 2 calls tools: pairs of a tool's name and a record ID without the case's name."""

    calls: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class Propose:
    """System 2 answers. A proposal that is not `true` has a claim that the records refute."""

    type: CorrectionType
    true: bool = True


@dataclass(frozen=True)
class Script:
    """One case, and how the models behave on it."""

    shape: Shape = "short"
    choice: CorrectionType = "refund_too_low"  # System 1's
    sure: bool = False  # not sure: `low_confidence`, so System 2 is asked
    turns: tuple[Use | Propose, ...] = (Propose("refund_too_low"),)
    # The first requests of a purpose get these, in every process anew; later ones are answered.
    trouble: dict[Purpose, tuple[Trouble | None, ...]] = field(default_factory=dict)
    reference_text: str = ""  # on the refund
    notes: int = 1


READ = Use((("get_record", "refund"),))
SHORT_CENTS = 4_000  # what is missing in a `short` case
PENDING = Propose("settlement_pending")
DOWN: tuple[Trouble, ...] = ("503",) * 20

SCRIPTS: dict[str, Script] = {
    # test_flow
    "clear": Script("clear"),
    "sure-pending": Script("pending", "settlement_pending", sure=True),
    "sure-short": Script(sure=True),
    "pending": Script("pending", "settlement_pending", turns=(PENDING,)),
    "pending-check-down": Script(
        "pending", "settlement_pending", turns=(PENDING,), trouble={"check": DOWN}
    ),
    "pending-check-fails": Script(
        "pending",
        "settlement_pending",
        turns=(
            Propose("settlement_pending", true=False),
            Propose("settlement_pending", true=False),
        ),
    ),
    "pending-s1-down": Script(
        "pending", "settlement_pending", turns=(PENDING,), trouble={"system1": DOWN}
    ),
    "pending-hostile-tool": Script(
        "pending", "settlement_pending", turns=(READ, PENDING), reference_text=HOSTILE
    ),
    "high": Script("high", sure=True),
    "s2-down": Script(trouble={"system2": DOWN}),
    "s2-refuses": Script(trouble={"system2": ("400",) * 20}),
    "recovers": Script(trouble={"system1": ("503", "503"), "system2": ("503", "503", "503")}),
    "too-many-notes": Script(notes=21),
    "violations": Script(turns=(Use((("get_record", "nothing"), ("delete_all", "refund"))),)),
    "unknown-to-worker": Script(),
    "cancelled": Script(turns=(READ, Propose("refund_too_low")), trouble={"system2": ("hold",)}),
    "cancelled-retry": Script(trouble={"system2": ("hold-503",)}),
    "outside": Script(reference_text=TEXT_MARKER, turns=(READ, Propose("refund_too_low"))),
    "arm-1": Script(),
    "arm-2": Script(reference_text=HOSTILE, turns=(READ, Propose("refund_too_low"))),
    "arm-both": Script(),
    "no-recording": Script(),
    # test_crashes
    "crash": Script(turns=(READ, Propose("refund_too_low"))),
    # test_recovery: a violation in the turn before the kill
    "killed": Script(
        turns=(Use((("get_record", "nothing"),)), Propose("refund_too_low")),
        trouble={"system2": (None, "hold")},
    ),
    "after-the-kill": Script(sure=True),
    # test_limits
    "paused": Script(trouble={"system2": ("503", "503")}),
    "slow": Script(trouble={"system1": ("offline",), "system2": ("slow",)}),
    "swept-start": Script(sure=True),
    "swept-decision": Script(sure=True),
    # test_worker
    "held": Script(trouble={"system1": ("hold",)}),
}


def make_case(name: str) -> RefundCase:
    """The case of that name. Names that no script has are short refunds that need no model."""
    script = SCRIPTS.get(name, Script())
    paid, fee, refunded, settled = {
        "short": (20_000, 4_000, 16_000, 16_000),
        "high": (200_000, 60_000, 130_000, 130_000),  # two dues, so two amounts too low
        "pending": (20_000, 0, 20_000, 0),
        "clear": (20_000, 0, 20_000, 20_000),
    }[script.shape]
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
                reference_text=f"{script.reference_text} [{name}]" if script.reference_text else "",
            ),
        ),
        settlement=Settlement(
            id=f"settlement-{name}",
            expected_cents=refunded,
            settled_cents=settled,
            settled_on=date(2026, 4, 20) if settled else None,
            due_on=date(2026, 5, 20),
        ),
        notes=tuple(
            Note(id=f"note-{number}-{name}", text=NOTE_MARKER) for number in range(script.notes)
        ),
    )


def candidate_ids(name: str, kind: CorrectionType) -> list[str]:
    """The IDs of a case's candidates of that type. The models choose the first."""
    return [c.id for c in compute_facts(make_case(name)).candidates if c.type == kind]


def candidate_id(name: str, kind: CorrectionType) -> str:
    """The candidate of that type that the models choose."""
    return candidate_ids(name, kind)[0]
