"""Shared types of the build contract, workflow IDs and the plug-in module loader."""

import hashlib
import importlib
import json
import pkgutil
from collections.abc import Iterable
from types import ModuleType
from typing import Annotated, Literal, Self, get_args

from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_serializer, model_validator

CorrectionType = Literal[
    "settlement_pending",
    "fee_retained_correctly",
    "duplicate_refund",
    "refund_too_low",
    "refund_too_high",
    "airline_short_settlement",
    "posted_to_wrong_booking",
    "chargeback_and_refund",
    "insufficient_evidence",
]
Reason = Literal[
    "low_confidence",
    "order_sensitive",
    "notes_contradict",
    "suspected_instruction",
    "not_enough_evidence",
    "high_value",
    "s1_unavailable",
]
CaseState = Literal[
    "queued",
    "investigating",
    "in_review",
    "decision_queued",
    "posted",
    "already_posted",
    "closed_match",
    "closed_no_correction",
    "closed_rejected",
    "cancelled",
]
Role = Literal["viewer", "operator", "approver", "senior_approver", "admin"]
Scope = Literal["cases:read", "investigations:read", "investigations:create", "reports:read"]
Relation = Literal["before", "same_day", "after"]

CANCELABLE_STATES: frozenset[str] = frozenset({"queued", "investigating", "in_review"})
FINAL_STATES: frozenset[str] = (
    frozenset(get_args(CaseState)) - CANCELABLE_STATES - {"decision_queued"}
)
NO_ACTION_TYPES: frozenset[str] = frozenset({"settlement_pending", "fee_retained_correctly"})

QUESTION = "question"  # the purpose of a call that answers a person, and what its ID begins with

Probability = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
Weight = Annotated[float, Field(allow_inf_nan=False)]
Amount = Annotated[StrictInt, Field(ge=0)]


class _Model(BaseModel):
    """Base of the contract types: immutable, and unknown fields are errors."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class Note(_Model):
    """A free-text note on a case."""

    id: str
    text: str


class Candidate(_Model):
    """One feasible correction over one set of records."""

    id: str
    type: CorrectionType
    record_ids: tuple[str, ...]
    amount_cents: Amount
    counterparty: str | None
    target_record_id: str | None = None


class Facts(_Model):
    """What code worked out about a case."""

    case_id: str
    differences: dict[str, StrictInt]
    day_counts: dict[str, int]
    candidates: tuple[Candidate, ...]
    amount_at_stake_cents: Amount
    clear_match: bool
    supported_no_action: frozenset[str]

    @field_serializer("supported_no_action", when_used="json")
    def _sorted(self, value: frozenset[str]) -> list[str]:
        """Write the set in an order that is the same in every process."""
        return sorted(value)


class S1Result(_Model):
    """System 1's answers for one case."""

    order_a: dict[str, Weight]
    order_b: dict[str, Weight]
    confidence_a: Probability
    confidence_b: Probability
    notes_contradict: Probability
    suspected_instruction: Probability
    enough_evidence: Probability


class Handoff(_Model):
    """What System 2 receives."""

    case_id: str
    facts: Facts
    notes: tuple[Note, ...]
    s1: S1Result | None
    reasons: tuple[Reason, ...]


class RecordExists(_Model):
    """Claim that a record exists."""

    kind: Literal["record_exists"] = "record_exists"
    record_id: str


class AmountEquals(_Model):
    """Claim that a field of a record holds an amount."""

    kind: Literal["amount_equals"] = "amount_equals"
    record_id: str
    field: str
    cents: StrictInt


class DateRelation(_Model):
    """Claim about the order of two dates."""

    kind: Literal["date_relation"] = "date_relation"
    record_a: str
    field_a: str
    relation: Relation
    record_b: str
    field_b: str


class NoteMeaning(_Model):
    """Claim about what a note says."""

    kind: Literal["note_meaning"] = "note_meaning"
    note_id: str
    statement: str


Claim = Annotated[
    RecordExists | AmountEquals | DateRelation | NoteMeaning, Field(discriminator="kind")
]


class Proposal(_Model):
    """System 2's proposed candidate and the claims behind it."""

    candidate_id: str
    claims: tuple[Claim, ...]
    explanation: str


class CheckResult(_Model):
    """Outcome of checking a proposal."""

    status: Literal["passed", "failed", "unavailable"]
    failed_claims: tuple[Claim, ...]
    supports_candidate: bool | None


class Objection(_Model):
    """What a failed check tells System 2 before its revision."""

    failed_claims: tuple[Claim, ...]
    supports_candidate: bool


class Decision(_Model):
    """A person's decision on a review item."""

    kind: Literal["approve", "reject", "replace"]
    candidate_id: str | None = None

    @model_validator(mode="after")
    def _only_replace_names_a_candidate(self) -> Self:
        """Require a candidate for `replace` and refuse one otherwise."""
        if (self.kind == "replace") != (self.candidate_id is not None):
            raise ValueError("candidate_id is set exactly when kind is 'replace'")
        return self


def case_workflow_id(run_id: str, case_id: str) -> str:
    """Workflow ID of one case in one run."""
    return f"case:{run_id}:{case_id}"


def decision_workflow_id(review_item_id: str) -> str:
    """Workflow ID of the decision on a review item."""
    return f"decision:{review_item_id}"


def question_workflow_id(question_id: str) -> str:
    """Workflow ID of a question about a case, which is also that of its calls."""
    return f"{QUESTION}:{question_id}"


def outside_run_id(interface: str, client_id: str, request_key: str) -> str:
    """Run ID of an outside request, the same in every process for the same three parts."""
    # JSON keeps the parts apart, whatever characters they hold.
    parts = json.dumps([interface, client_id, request_key])
    return hashlib.sha256(parts.encode("ascii")).hexdigest()


class ModuleLoadError(RuntimeError):
    """A module in `cli/` or `interfaces/` could not be loaded."""


def load_modules(package: str, path: Iterable[str]) -> list[ModuleType]:
    """Import every public module found on a package's path, in name order."""
    modules = []
    for name in sorted(info.name for info in pkgutil.iter_modules(path)):
        if name.startswith("_"):
            continue
        full_name = f"{package}.{name}"
        try:
            modules.append(importlib.import_module(full_name))
        except (Exception, SystemExit) as error:
            raise ModuleLoadError(f"could not load {full_name}: {error}") from error
    return modules
