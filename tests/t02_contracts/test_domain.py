"""Section 2 types: values, strictness, immutability and JSON round trips."""

import json
import re
import subprocess
import sys
from typing import get_args

import pytest
from pydantic import BaseModel, TypeAdapter, ValidationError

from recon import domain
from recon.domain import (
    AmountEquals,
    Candidate,
    CheckResult,
    Claim,
    DateRelation,
    Decision,
    Facts,
    Handoff,
    Note,
    NoteMeaning,
    Objection,
    Proposal,
    RecordExists,
    S1Result,
)

CANDIDATE = Candidate(
    id="c-1",
    type="posted_to_wrong_booking",
    record_ids=("r-1", "r-2"),
    amount_cents=4_000,
    counterparty="booking",
    target_record_id="b-2",
)
FACTS = Facts(
    case_id="case-1",
    differences={"refund": -4_000},
    day_counts={"refund_to_settlement": 3},
    candidates=(CANDIDATE,),
    amount_at_stake_cents=4_000,
    clear_match=False,
    supported_no_action=frozenset(f"c-{number}" for number in range(20)),
)
S1 = S1Result(
    order_a={"c-1": 0.75, "c-2": 0.25},
    order_b={"c-1": 0.5, "c-2": 0.5},
    confidence_a=0.75,
    confidence_b=0.5,
    notes_contradict=0.0,
    suspected_instruction=1.0,
    enough_evidence=0.875,
)
CLAIMS: tuple[Claim, ...] = (
    RecordExists(record_id="r-1"),
    AmountEquals(record_id="r-1", field="amount", cents=-4_000),
    DateRelation(
        record_a="r-1", field_a="paid", relation="before", record_b="r-2", field_b="settled"
    ),
    NoteMeaning(note_id="n-1", statement="The airline cancelled the flight."),
)
MODELS: list[BaseModel] = [
    CANDIDATE,
    FACTS,
    S1,
    *CLAIMS,
    Note(id="n-1", text="Ακύρωση από την αεροπορική"),
    Handoff(
        case_id="case-1",
        facts=FACTS,
        notes=(Note(id="n-1", text="hello"),),
        s1=S1,
        reasons=("low_confidence", "high_value"),
    ),
    Handoff(case_id="case-1", facts=FACTS, notes=(), s1=None, reasons=("s1_unavailable",)),
    Proposal(candidate_id="c-1", claims=CLAIMS, explanation="Because."),
    CheckResult(status="failed", failed_claims=CLAIMS, supports_candidate=False),
    CheckResult(status="unavailable", failed_claims=(), supports_candidate=None),
    Objection(failed_claims=CLAIMS[:1], supports_candidate=True),
    Decision(kind="approve"),
    Decision(kind="replace", candidate_id="c-1"),
]


def test_literal_values() -> None:
    assert set(get_args(domain.CorrectionType)) == {
        "settlement_pending",
        "fee_retained_correctly",
        "duplicate_refund",
        "refund_too_low",
        "refund_too_high",
        "airline_short_settlement",
        "posted_to_wrong_booking",
        "chargeback_and_refund",
        "insufficient_evidence",
    }
    assert set(get_args(domain.Reason)) == {
        "low_confidence",
        "order_sensitive",
        "notes_contradict",
        "suspected_instruction",
        "not_enough_evidence",
        "high_value",
        "s1_unavailable",
    }
    assert set(get_args(domain.Role)) == {
        "viewer",
        "operator",
        "approver",
        "senior_approver",
        "admin",
    }
    assert set(get_args(domain.Scope)) == {
        "cases:read",
        "investigations:read",
        "investigations:create",
        "reports:read",
    }
    assert set(get_args(domain.Relation)) == {"before", "same_day", "after"}


def test_states_and_their_groups() -> None:
    final = {
        "posted",
        "already_posted",
        "closed_match",
        "closed_no_correction",
        "closed_rejected",
        "cancelled",
    }
    cancelable = {"queued", "investigating", "in_review"}
    assert final == domain.FINAL_STATES
    assert cancelable == domain.CANCELABLE_STATES
    assert set(get_args(domain.CaseState)) == final | cancelable | {"decision_queued"}
    assert {"settlement_pending", "fee_retained_correctly"} == domain.NO_ACTION_TYPES


@pytest.mark.parametrize("model", MODELS, ids=lambda model: type(model).__name__)
def test_json_round_trip(model: BaseModel) -> None:
    text = model.model_dump_json()
    assert type(model).model_validate_json(text) == model
    assert type(model).model_validate(json.loads(text)) == model


@pytest.mark.parametrize("model", MODELS, ids=lambda model: type(model).__name__)
def test_models_are_frozen(model: BaseModel) -> None:
    field = next(iter(type(model).model_fields))
    with pytest.raises(ValidationError, match="frozen"):
        setattr(model, field, getattr(model, field))


@pytest.mark.parametrize("model", MODELS, ids=lambda model: type(model).__name__)
def test_unknown_fields_are_rejected(model: BaseModel) -> None:
    data = json.loads(model.model_dump_json()) | {"surprise": 1}
    with pytest.raises(ValidationError, match="surprise"):
        type(model).model_validate(data)


def test_sequences_cannot_be_changed() -> None:
    assert isinstance(FACTS.candidates, tuple)
    assert isinstance(FACTS.supported_no_action, frozenset)
    assert isinstance(CANDIDATE.record_ids, tuple)
    parsed = Proposal.model_validate({"candidate_id": "c", "claims": [], "explanation": ""})
    assert parsed.claims == ()


def test_sets_are_written_in_a_stable_order() -> None:
    """Python orders sets differently in each process, which would change request hashes."""
    written = json.loads(FACTS.model_dump_json())["supported_no_action"]
    assert written == sorted(FACTS.supported_no_action)
    assert FACTS.model_dump(mode="json")["supported_no_action"] == written


@pytest.mark.parametrize("cents", [40.5, 40.0, "4000", True, None])
def test_cents_are_strict_integers(cents: object) -> None:
    candidate = CANDIDATE.model_dump() | {"amount_cents": cents}
    with pytest.raises(ValidationError, match="amount_cents"):
        Candidate.model_validate(candidate)
    with pytest.raises(ValidationError, match="amount_at_stake_cents"):
        Facts.model_validate(FACTS.model_dump() | {"amount_at_stake_cents": cents})
    with pytest.raises(ValidationError, match="differences"):
        Facts.model_validate(FACTS.model_dump() | {"differences": {"refund": cents}})
    with pytest.raises(ValidationError, match="cents"):
        AmountEquals.model_validate({"record_id": "r", "field": "amount", "cents": cents})


def test_candidate_amount_is_not_negative() -> None:
    assert Candidate.model_validate(CANDIDATE.model_dump() | {"amount_cents": 0})
    with pytest.raises(ValidationError, match="amount_cents"):
        Candidate.model_validate(CANDIDATE.model_dump() | {"amount_cents": -1})


def test_target_record_is_optional() -> None:
    made = Candidate(
        id="c", type="refund_too_low", record_ids=("r",), amount_cents=1, counterparty="customer"
    )
    assert made.target_record_id is None


@pytest.mark.parametrize("claim", CLAIMS, ids=lambda claim: claim.kind)
def test_claims_are_told_apart_by_kind(claim: Claim) -> None:
    adapter: TypeAdapter[Claim] = TypeAdapter(Claim)
    data = json.loads(claim.model_dump_json())
    assert type(adapter.validate_python(data)) is type(claim)
    del data["kind"]
    with pytest.raises(ValidationError, match="kind"):
        adapter.validate_python(data)


def test_claim_kinds() -> None:
    assert [claim.kind for claim in CLAIMS] == [
        "record_exists",
        "amount_equals",
        "date_relation",
        "note_meaning",
    ]
    with pytest.raises(ValidationError, match="kind"):
        TypeAdapter(Claim).validate_python({"kind": "vibes", "record_id": "r"})


def test_handoff_must_state_the_system_1_result() -> None:
    """A forgotten result must not look like a System 1 failure."""
    data = {"case_id": "c", "facts": FACTS.model_dump(), "notes": (), "reasons": ()}
    with pytest.raises(ValidationError, match="s1"):
        Handoff.model_validate(data)


@pytest.mark.parametrize(
    "field",
    [
        "confidence_a",
        "confidence_b",
        "notes_contradict",
        "suspected_instruction",
        "enough_evidence",
    ],
)
@pytest.mark.parametrize("value", [-0.01, 1.01, float("nan")])
def test_system_1_scores_are_probabilities(field: str, value: float) -> None:
    with pytest.raises(ValidationError, match=field):
        S1Result.model_validate(S1.model_dump() | {field: value})


def test_unknown_type_reason_and_status_are_rejected() -> None:
    with pytest.raises(ValidationError, match="type"):
        Candidate.model_validate(CANDIDATE.model_dump() | {"type": "refund_lost"})
    with pytest.raises(ValidationError, match="reasons"):
        Handoff(case_id="c", facts=FACTS, notes=(), s1=None, reasons=("hunch",))  # type: ignore[arg-type]
    with pytest.raises(ValidationError, match="status"):
        CheckResult(status="maybe", failed_claims=(), supports_candidate=True)  # type: ignore[arg-type]


def test_only_replace_names_a_candidate() -> None:
    with pytest.raises(ValidationError):
        Decision(kind="replace")
    with pytest.raises(ValidationError):
        Decision(kind="reject", candidate_id="c-1")
    with pytest.raises(ValidationError):
        Decision(kind="approve", candidate_id="c-1")
    with pytest.raises(ValidationError):
        Decision(kind="postpone")  # type: ignore[arg-type]


def test_workflow_ids() -> None:
    assert domain.case_workflow_id("run-1", "case-9") == "case:run-1:case-9"
    assert domain.decision_workflow_id("item-3") == "decision:item-3"


def test_outside_run_id_separates_its_parts() -> None:
    made = domain.outside_run_id("mcp", "client-1", "request-1")
    assert re.fullmatch(r"[0-9a-f]{32,}", made)
    assert made == domain.outside_run_id("mcp", "client-1", "request-1")
    parts = [
        ("mcp", "client-1", "request-1"),
        ("a2a", "client-1", "request-1"),
        ("mcp", "client-1r", "equest-1"),
        ("mcp", "client-", "1request-1"),
        ("mcp", "client:1", "2"),
        ("mcp", "client", "1:2"),
        ("mcp", "client|1", "2"),
        ("mcp", "client", "1|2"),
    ]
    assert len({domain.outside_run_id(*part) for part in parts}) == len(parts)


@pytest.mark.integration
def test_outside_run_id_is_the_same_in_another_process() -> None:
    code = "from recon.domain import outside_run_id as f; print(f('mcp', 'client-1', 'request-1'))"
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=60, check=True
    )
    assert result.stdout.strip() == domain.outside_run_id("mcp", "client-1", "request-1")
