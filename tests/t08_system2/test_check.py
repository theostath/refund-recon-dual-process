"""`recon.check`: claims tested by code, and one request to Jev for the rest."""

from typing import cast

import pytest
from t08_fake import FakeModels
from t08_support import (
    AMOUNT,
    CASE,
    DATES,
    EXISTS,
    FACTS,
    FEE,
    MEANING,
    WRONG,
    make_call,
    proposal,
)

from recon.check import check_proposal, code_failures
from recon.domain import (
    AmountEquals,
    CheckResult,
    Claim,
    DateRelation,
    NoteMeaning,
    Proposal,
    RecordExists,
    Relation,
)
from recon.models import Call, ModelAccess, ProviderError
from recon.system1 import shown_records


def check(
    models: FakeModels,
    given: Proposal,
    texts: dict[str, str] | None = None,
    use_jev: bool = True,
    call: Call | None = None,
) -> CheckResult:
    """Check a proposal for `CASE`."""
    return check_proposal(
        cast(ModelAccess, models),
        call or make_call(),
        case=CASE,
        facts=FACTS,
        proposal=given,
        reference_texts=texts or {},
        use_jev=use_jev,
    )


# Code


@pytest.mark.parametrize(
    ("record_id", "exists"),
    [
        ("booking-1", True),
        ("chargeback-1", True),
        ("booking-3", True),
        ("booking-9", False),
        ("note-1", False),
        ("Refund-1", False),
        ("", False),
    ],
)
def test_record_exists(record_id: str, exists: bool) -> None:
    claim = RecordExists(record_id=record_id)
    assert code_failures(CASE, [claim]) == (() if exists else (claim,))


@pytest.mark.parametrize(
    ("record_id", "field", "cents", "true"),
    [
        ("payment-1", "amount_cents", 20_000, True),
        ("payment-1", "amount", 20_000, True),
        ("payment-1", "amount", 200, False),
        ("refund-2", "amount", 3_000, True),
        ("refund-2", "amount", 13_000, False),  # the other refund's
        ("chargeback-1", "amount", 700, True),
        ("chargeback-1", "amount", -700, False),
        ("fare-1", "cancellation_fee", 4_000, True),
        ("fare-1", "cancellation_fee_cents", 4_001, False),
        ("settlement-1", "expected", 16_000, True),
        ("settlement-1", "settled_cents", 0, True),
        ("settlement-1", "settled", 16_000, False),
        ("booking-2", "refund_outstanding", 3_000, True),
        ("booking-2", "refund_outstanding_cents", 0, False),
        ("booking-1", "amount", 0, False),
        ("refund-1", "position", 1, False),
        ("refund-1", "__dict__", 0, False),
        ("refund-1", "", 0, False),
        ("booking-9", "amount", 0, False),
    ],
)
def test_amount_equals(record_id: str, field: str, cents: int, true: bool) -> None:
    claim = AmountEquals(record_id=record_id, field=field, cents=cents)
    assert code_failures(CASE, [claim]) == (() if true else (claim,))


@pytest.mark.parametrize(
    ("a", "b", "true"),
    [
        (("refund-1", "refunded_on"), ("refund-2", "refunded_on"), "before"),
        (("refund-2", "refunded_on"), ("refund-1", "refunded_on"), "after"),
        (("refund-1", "refunded_on"), ("refund-1", "refunded_on"), "same_day"),
        (("payment-1", "paid_on"), ("booking-1", "cancelled_on"), "before"),
        (("chargeback-1", "opened_on"), ("as_of", "as_of"), "before"),
        (("settlement-1", "due_on"), ("as_of", "as_of"), "after"),
        (("settlement-1", "settled_on"), ("as_of", "as_of"), None),  # nothing settled
        (("refund-1", "amount_cents"), ("refund-2", "amount_cents"), None),
        (("refund-1", "opened_on"), ("refund-2", "refunded_on"), None),
        (("booking-9", "cancelled_on"), ("booking-1", "cancelled_on"), None),
        (("booking-1", "as_of"), ("booking-1", "cancelled_on"), None),
        (("refund-1", "id"), ("refund-2", "id"), None),
    ],
)
def test_date_relation(a: tuple[str, str], b: tuple[str, str], true: str | None) -> None:
    relations: tuple[Relation, ...] = ("before", "same_day", "after")
    claims = [
        DateRelation(record_a=a[0], field_a=a[1], relation=r, record_b=b[0], field_b=b[1])
        for r in relations
    ]
    assert code_failures(CASE, claims) == tuple(c for c in claims if c.relation != true)


def test_failures_keep_their_order_and_leave_note_claims_out() -> None:
    missing = RecordExists(record_id="booking-9")
    note = NoteMeaning(note_id="note-9", statement="x")
    assert code_failures(CASE, [WRONG, EXISTS, note, missing, AMOUNT]) == (WRONG, missing)


# The verdict


def test_a_supported_proposal_passes_with_one_request() -> None:
    models = FakeModels()
    result = check(models, proposal(EXISTS, AMOUNT, DATES, MEANING))
    assert result == CheckResult(status="passed", failed_claims=(), supports_candidate=True)
    assert models.count == 1


def test_no_claims_fails_without_a_request() -> None:
    models = FakeModels()
    empty = Proposal(candidate_id=FEE.id, claims=(), explanation="Sure.")
    result = check(models, empty)
    assert result == CheckResult(status="failed", failed_claims=(), supports_candidate=False)
    assert models.count == 0


@pytest.mark.parametrize(("value", "passes"), [(0.81, True), (0.8099, False)])
@pytest.mark.parametrize("question", ["supports_candidate", "claim_1"])
def test_jev_must_reach_the_threshold(question: str, value: float, passes: bool) -> None:
    result = check(FakeModels(checks=[{question: value}]), proposal(EXISTS, MEANING))
    assert result == CheckResult(
        status="passed" if passes else "failed",
        failed_claims=(MEANING,) if question == "claim_1" and not passes else (),
        supports_candidate=question == "claim_1" or passes,
    )


def test_every_objection_is_gathered_in_the_order_of_the_proposal() -> None:
    second = NoteMeaning(note_id="note-2", statement="The customer asks for money.")
    models = FakeModels(checks=[{"claim_0": 0.1, "claim_3": 0.9, "supports_candidate": 0.2}])
    result = check(models, proposal(MEANING, WRONG, EXISTS, second))
    assert result.failed_claims == (MEANING, WRONG)
    assert (result.status, result.supports_candidate) == ("failed", False)
    assert models.count == 1


def test_a_code_failure_is_enough() -> None:
    result = check(FakeModels(), proposal(EXISTS, WRONG))
    assert result == CheckResult(status="failed", failed_claims=(WRONG,), supports_candidate=True)


@pytest.mark.parametrize("source", ["note-9", "refund-1", ""])
def test_a_claim_about_text_that_was_not_shown_fails_unasked(source: str) -> None:
    # `refund-1` has a reference text, but System 2 did not get it.
    claim = NoteMeaning(note_id=source, statement="It is a duplicate.")
    models = FakeModels()
    result = check(models, proposal(claim, MEANING), {"refund-2": "Other text."})
    assert (result.status, result.failed_claims) == ("failed", (claim,))
    assert models.checked[0].questions.keys() == {"supports_candidate", "claim_1"}


def test_a_claim_may_cite_reference_text_that_was_given() -> None:
    claim = NoteMeaning(note_id="refund-1", statement="It is a duplicate.")
    models = FakeModels()
    assert check(models, proposal(claim), {"refund-1": "Repeated."}).status == "passed"
    assert models.checked[0].questions.keys() == {"supports_candidate", "claim_0"}


# The request


def test_jev_sees_the_evidence_and_the_claims_only() -> None:
    models = FakeModels()
    cited = NoteMeaning(note_id="booking-2", statement="Second statement")
    texts = {"refund-1": "Κείμενο one", "booking-2": "Two"}
    check(models, proposal(EXISTS, MEANING, cited), texts)
    (request,) = models.checked
    state = request.state
    assert state.keys() == {
        "records",
        "facts",
        "candidates",
        "proposed_candidate_id",
        "untrusted_notes",
        "untrusted_reference_texts",
        "claims",
    }
    assert state["records"] == shown_records(CASE)
    assert state["proposed_candidate_id"] == FEE.id
    assert [c["id"] for c in state["candidates"]] == [c.id for c in FACTS.candidates]
    assert state["untrusted_notes"] == [{"id": n.id, "text": n.text} for n in CASE.notes]
    assert state["untrusted_reference_texts"] == [
        {"id": "booking-2", "text": "Two"},
        {"id": "refund-1", "text": "Κείμενο one"},
    ]
    assert state["claims"] == {
        "claim_1": {"source_id": "note-1", "statement": MEANING.statement},
        "claim_2": {"source_id": "booking-2", "statement": "Second statement"},
    }
    for hidden in ("EXPLANATION-MARKER", "Παρατήρηση", "run-marker", "case-marker"):
        assert hidden not in request.body


def test_questions_name_their_claim_and_hold_no_outside_text() -> None:
    models = FakeModels()
    cited = NoteMeaning(note_id="refund-1", statement="STATEMENT-MARKER two")
    check(models, proposal(MEANING, EXISTS, cited), {"refund-1": "REFERENCE-MARKER"})
    questions = models.checked[0].questions
    assert questions.keys() == {"supports_candidate", "claim_0", "claim_2"}
    for name in ("claim_0", "claim_2"):
        assert name in str(questions[name]["instructions"])
    assert questions["supports_candidate"]["instructions"]
    for text in ("STATEMENT-MARKER", "REFERENCE-MARKER", *(note.text for note in CASE.notes)):
        assert text not in str(questions)


def test_only_the_purpose_of_the_call_changes() -> None:
    models = FakeModels()
    call = make_call()
    check(models, proposal(), call=call)
    sent = models.checked[0].call
    assert sent.purpose == "check"
    assert {**vars(sent), "purpose": call.purpose} == vars(call)


# Without Jev, and with Jev down


@pytest.mark.parametrize(
    ("claims", "expected"),
    [
        (
            (EXISTS, NoteMeaning(note_id="note-9", statement="x")),
            CheckResult(status="passed", failed_claims=(), supports_candidate=None),
        ),
        (
            (WRONG, MEANING),
            CheckResult(status="failed", failed_claims=(WRONG,), supports_candidate=None),
        ),
        ((), CheckResult(status="failed", failed_claims=(), supports_candidate=False)),
    ],
)
def test_the_arm_without_jev_uses_code_only(
    claims: tuple[Claim, ...], expected: CheckResult
) -> None:
    models = FakeModels()
    given = Proposal(candidate_id=FEE.id, claims=claims, explanation="")
    assert check(models, given, use_jev=False) == expected
    assert models.count == 0


def test_errors_pass_through_for_the_caller_to_retry() -> None:
    error = ProviderError("down", "typesafe", 503)
    with pytest.raises(ProviderError) as caught:
        check(FakeModels(checks=[error]), proposal())
    assert caught.value is error


def test_an_unlisted_candidate_is_a_mistake_of_the_caller() -> None:
    models = FakeModels()
    with pytest.raises(ValueError, match="c-unlisted"):
        check(models, proposal(chosen="c-unlisted"))
    assert models.count == 0
