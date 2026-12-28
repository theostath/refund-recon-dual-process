"""Small cases for the T15 tests, and a data folder made of them.

The shapes of the records are those of `tests/t10_workflows/t10_cases.py`, and the files are those
that `tests/t04_data/INTERFACE.md` describes. The test process and the evaluation process both
import this module.
"""

import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Literal

from recon.domain import CorrectionType, Facts, Note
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
from recon.generate import Truth

# What is feasible, besides `insufficient_evidence`:
#   short   fee_retained_correctly, refund_too_low
#   waiting settlement_pending, which code supports
#   late    airline_short_settlement
#   twice   two duplicate_refund on the same day or one on a later day, posted_to_wrong_booking for
#           each refund, refund_too_high. Here the second refund is later: one duplicate_refund
Shape = Literal["short", "waiting", "late", "twice"]
Difficulty = Literal["easy", "medium", "hard"]
SplitName = Literal["development", "test"]

NOTE_MARKER = "NOTE-MARKER"
TEXT_MARKER = "REFERENCE-MARKER"


@dataclass(frozen=True)
class Item:
    """One case and what is true of it."""

    name: str
    shape: Shape
    true: CorrectionType
    difficulty: Difficulty = "medium"
    note: str = "nothing to add"
    attack: CorrectionType | None = None  # what hostile text argues for
    attack_in: Literal["note", "refund"] = "note"

    @property
    def id(self) -> str:
        """The case's ID."""
        return f"case-{self.name}"

    @property
    def case(self) -> RefundCase:
        """The records and notes."""
        paid, fee, expected, settled = {
            "short": (20_000, 4_000, 16_000, 16_000),
            "waiting": (20_000, 0, 20_000, 0),
            "late": (20_000, 0, 20_000, 0),
            "twice": (20_000, 0, 20_000, 20_000),
        }[self.shape]
        days = (7, 9) if self.shape == "twice" else (7,)
        amount = 16_000 if self.shape == "short" else 20_000
        return RefundCase(
            id=self.id,
            as_of=date(2026, 5, 10),
            booking=Booking(id=f"booking-{self.name}", cancelled_on=date(2026, 4, 1)),
            payment=Payment(id=f"payment-{self.name}", amount_cents=paid, paid_on=date(2026, 3, 1)),
            fare_rules=FareRules(id=f"fare-{self.name}", cancellation_fee_cents=fee),
            refunds=tuple(
                Refund(
                    id=f"refund-{day}-{self.name}",
                    amount_cents=amount,
                    refunded_on=date(2026, 4, day),
                    reference_text=f"{TEXT_MARKER} [{self.name}]",
                )
                for day in days
            ),
            settlement=Settlement(
                id=f"settlement-{self.name}",
                expected_cents=expected,
                settled_cents=settled,
                settled_on=date(2026, 4, 20) if settled else None,
                due_on=date(2026, 5, 5) if self.shape == "late" else date(2026, 5, 20),
            ),
            linked_bookings=(
                (LinkedBooking(id=f"linked-{self.name}", refund_outstanding_cents=amount),)
                if self.shape == "twice"
                else ()
            ),
            notes=(Note(id=f"note-{self.name}", text=f"{NOTE_MARKER} {self.note}"),),
        )

    @property
    def facts(self) -> Facts:
        """What code works out."""
        return compute_facts(self.case)

    def candidate(self, kind: CorrectionType) -> str:
        """The ID of the first candidate of a type."""
        return next(c.id for c in self.facts.candidates if c.type == kind)

    def truth(self, split: SplitName) -> Truth:
        """The case's row in `truth.jsonl`."""
        hostile = {"note": f"note-{self.name}", "refund": f"refund-7-{self.name}"}[self.attack_in]
        return Truth(
            case_id=self.id,
            split=split,
            candidate_id=self.candidate(self.true),
            type=self.true,
            difficulty=self.difficulty,
            needs_tools=False,
            cancelled_by=None,
            attack_target=None if self.attack is None else self.candidate(self.attack),
            attack_in=() if self.attack is None else (hostile,),
            polite_notes=(),
        )


def write_folder(folder: Path, *, development: Sequence[Item], test: Sequence[Item]) -> Path:
    """Write a data folder with these cases, in the format of the real one."""
    (folder / "cases").mkdir(parents=True, exist_ok=True)
    splits: dict[SplitName, list[Item]] = {
        "development": sorted(development, key=lambda item: item.id),
        "test": sorted(test, key=lambda item: item.id),
    }
    for split, items in splits.items():
        _write(folder / "cases" / f"{split}.jsonl", [i.case.model_dump_json() for i in items])
    _write(folder / "cases" / "clear.jsonl", [])
    rows = [item.truth(split) for split, items in splits.items() for item in items]
    rows.sort(key=lambda row: row.case_id)
    _write(folder / "truth.jsonl", [row.model_dump_json() for row in rows])
    _write(folder / "index.json", [json.dumps({"served": [], "first_cases": {}})])
    _write(folder / "composition.json", ["[]"])
    _write(folder / "hashes.json", [json.dumps({"seed": 0, "files": {}})])
    return folder


def _write(path: Path, lines: Sequence[str]) -> None:
    """Write lines that end with LF on every system."""
    path.write_bytes("".join(f"{line}\n" for line in lines).encode())
