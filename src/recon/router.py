"""Which cases go to System 2, and which may close without a person (section 3, steps 3 and 6).

Everything here is pure: the result depends on the arguments alone.
"""

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import Literal

from recon.config import Limits, Thresholds
from recon.domain import NO_ACTION_TYPES, CheckResult, Facts, Reason, S1Result

_BLOCKS_CLOSING: frozenset[Reason] = frozenset(
    {"high_value", "suspected_instruction", "notes_contradict", "s1_unavailable"}
)


@dataclass(frozen=True)
class Route:
    """Why a case is not settled by System 1, its choice, and what happens next."""

    reasons: tuple[Reason, ...]
    candidate_id: str | None
    action: Literal["system2", "close", "review"]


def route(facts: Facts, s1: S1Result | None, *, thresholds: Thresholds, limits: Limits) -> Route:
    """The reasons in the order of section 3, System 1's choice and the next step.

    `s1` is None when System 1 failed. A clear match closes before this and is refused.
    """
    if facts.clear_match:
        raise ValueError(f"{facts.case_id} is a clear match, which closes without the router")
    high_value = facts.amount_at_stake_cents >= limits.high_value_cents
    chosen: str | None = None
    found: list[tuple[Reason, bool]]
    if s1 is None:
        found = [("high_value", high_value), ("s1_unavailable", True)]
    else:
        chosen = first_choice(facts, s1.order_a)
        other = first_choice(facts, s1.order_b)
        unsure = _insufficient_ids(facts)
        found = [
            ("low_confidence", min(s1.confidence_a, s1.confidence_b) < thresholds.confidence),
            ("order_sensitive", chosen != other),
            ("notes_contradict", s1.notes_contradict > thresholds.notes_contradict),
            (
                "suspected_instruction",
                s1.suspected_instruction > thresholds.suspected_instruction,
            ),
            (
                "not_enough_evidence",
                s1.enough_evidence < thresholds.enough_evidence
                or chosen in unsure
                or other in unsure,
            ),
            ("high_value", high_value),
        ]
    reasons = tuple(reason for reason, applies in found if applies)
    if reasons:
        return Route(reasons, chosen, "system2")
    closes = may_close(facts, chosen, reasons, check=None)
    return Route(reasons, chosen, "close" if closes else "review")


def may_close(
    facts: Facts,
    candidate_id: str | None,
    reasons: Collection[Reason],
    *,
    check: CheckResult | None,
) -> bool:
    """Whether the case may close without a person with this candidate.

    `check` is the check of System 2's proposal, or None if System 2 was never asked, which is
    only so when there is no reason. `reasons` are all the reasons of the case.
    """
    chosen = next((c for c in facts.candidates if c.id == candidate_id), None)
    if chosen is None or chosen.type not in NO_ACTION_TYPES:
        return False
    if chosen.id not in facts.supported_no_action:
        return False
    harmless = NO_ACTION_TYPES | {"insufficient_evidence"}
    if any(c.type not in harmless for c in facts.candidates if c.id != chosen.id):
        return False
    if not _BLOCKS_CLOSING.isdisjoint(reasons):
        return False
    if check is None:
        return not reasons
    return check.status == "passed"


def first_choice(facts: Facts, probabilities: Mapping[str, float]) -> str:
    """The most probable candidate.

    A tie goes to `insufficient_evidence` if it is among the tied, else to the lowest ID.
    """
    top = max(probabilities.values())
    tied = {candidate_id for candidate_id, value in probabilities.items() if value == top}
    return min(tied & _insufficient_ids(facts) or tied)


def _insufficient_ids(facts: Facts) -> set[str]:
    """The IDs of the `insufficient_evidence` candidates."""
    return {c.id for c in facts.candidates if c.type == "insufficient_evidence"}
