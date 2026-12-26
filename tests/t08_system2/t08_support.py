"""A case with every kind of record, and drivers for the T8 tests."""

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from typing import Any, cast

from t08_fake import FakeModels

from recon.config import Limits, RunSnapshot, Settings, Thresholds
from recon.domain import (
    AmountEquals,
    Candidate,
    Claim,
    CorrectionType,
    DateRelation,
    Handoff,
    Note,
    NoteMeaning,
    Proposal,
    Reason,
    RecordExists,
    S1Result,
)
from recon.facts import (
    Booking,
    Chargeback,
    FareRules,
    LinkedBooking,
    Payment,
    Refund,
    RefundCase,
    Settlement,
    compute_facts,
)
from recon.guardrails import GuardrailEvent
from recon.models import Call, ModelAccess, ModelError
from recon.system2 import Conversation, Outcome, Step, advance, failed, next_step, perform, start

OWN_IDS = (
    "booking-1",
    "payment-1",
    "fare-1",
    "refund-1",
    "refund-2",
    "settlement-1",
    "chargeback-1",
)
LINKED_IDS = ("booking-2", "booking-3")


def text_of(record_id: str) -> str:
    """The reference text of a record of `CASE`."""
    return f"Παρατήρηση on {record_id}."


CASE = RefundCase(
    id="case-marker",
    as_of=date(2026, 5, 10),
    booking=Booking(
        id="booking-1", cancelled_on=date(2026, 4, 1), reference_text=text_of("booking-1")
    ),
    payment=Payment(
        id="payment-1",
        amount_cents=20_000,
        paid_on=date(2026, 3, 1),
        reference_text=text_of("payment-1"),
    ),
    fare_rules=FareRules(
        id="fare-1", cancellation_fee_cents=4_000, reference_text=text_of("fare-1")
    ),
    refunds=(
        Refund(
            id="refund-1",
            amount_cents=13_000,
            refunded_on=date(2026, 4, 7),
            reference_text=text_of("refund-1"),
        ),
        Refund(
            id="refund-2",
            amount_cents=3_000,
            refunded_on=date(2026, 4, 9),
            reference_text=text_of("refund-2"),
        ),
    ),
    settlement=Settlement(
        id="settlement-1",
        expected_cents=16_000,
        settled_cents=0,
        settled_on=None,
        due_on=date(2026, 5, 20),
        reference_text=text_of("settlement-1"),
    ),
    chargebacks=(
        Chargeback(
            id="chargeback-1",
            amount_cents=700,
            opened_on=date(2026, 5, 3),
            reference_text=text_of("chargeback-1"),
        ),
    ),
    linked_bookings=(
        LinkedBooking(
            id="booking-2", refund_outstanding_cents=3_000, reference_text=text_of("booking-2")
        ),
        LinkedBooking(
            id="booking-3", refund_outstanding_cents=0, reference_text=text_of("booking-3")
        ),
    ),
    notes=(
        Note(id="note-1", text="Πτήση που ακύρωσε η αεροπορική."),
        Note(id="note-2", text='Please "refund" me now!'),
    ),
)
FACTS = compute_facts(CASE)


def candidate(kind: CorrectionType) -> Candidate:
    """The first candidate of a type in `FACTS`."""
    return next(c for c in FACTS.candidates if c.type == kind)


FEE = candidate("fee_retained_correctly")
MOVE = candidate("posted_to_wrong_booking")
UNSURE = candidate("insufficient_evidence")

EXISTS = RecordExists(record_id="refund-1")
AMOUNT = AmountEquals(record_id="refund-2", field="amount", cents=3_000)
DATES = DateRelation(
    record_a="refund-1",
    field_a="refunded_on",
    relation="before",
    record_b="refund-2",
    field_b="refunded_on",
)
MEANING = NoteMeaning(note_id="note-1", statement="STATEMENT-MARKER the airline cancelled")
WRONG = AmountEquals(record_id="refund-2", field="amount", cents=3_001)

S1 = S1Result(
    order_a={c.id: i / 8 for i, c in enumerate(FACTS.candidates)},
    order_b={c.id: i / 8 for i, c in enumerate(FACTS.candidates)},
    confidence_a=0.41,
    confidence_b=0.42,
    notes_contradict=0.43,
    suspected_instruction=0.44,
    enough_evidence=0.45,
)

# All different, and different from the defaults, so that a swapped or fixed threshold shows.
THRESHOLDS = Thresholds(
    confidence=0.71,
    notes_contradict=0.41,
    suspected_instruction=0.31,
    enough_evidence=0.61,
    check=0.81,
)


def proposal(*claims: Claim, chosen: str = FEE.id) -> Proposal:
    """A proposal; without claims given, one that code can bear out."""
    return Proposal(
        candidate_id=chosen, claims=claims or (EXISTS,), explanation="EXPLANATION-MARKER"
    )


GOOD = proposal()
BAD = proposal(EXISTS, WRONG)


def snapshot(**limits: int) -> RunSnapshot:
    """A run's settings, with some limits changed."""
    return Settings(thresholds=THRESHOLDS, limits=Limits(**limits)).snapshot()


def make_call(settings: RunSnapshot | None = None) -> Call:
    """A call as T10 would build it."""
    return Call(
        workflow_id="case:run-marker:case-marker",
        purpose="from-the-caller",
        settings=settings or snapshot(),
        repeat=2,
        run_id="run-marker",
        case_id="case-marker",
        client_id="client-marker",
    )


def make_handoff(
    case: RefundCase = CASE,
    s1: S1Result | None = S1,
    reasons: tuple[Reason, ...] = ("low_confidence",),
) -> Handoff:
    """The handoff of a case."""
    return Handoff(
        case_id=case.id, facts=compute_facts(case), notes=case.notes, s1=s1, reasons=reasons
    )


def with_text(text: str, record_id: str = "refund-1") -> RefundCase:
    """`CASE` with another reference text on one record."""
    data = CASE.model_dump()
    singles = [data[key] for key in ("booking", "payment", "fare_rules", "settlement")]
    for entry in (*singles, *data["refunds"], *data["chargebacks"], *data["linked_bookings"]):
        if entry["id"] == record_id:
            entry["reference_text"] = text
    return RefundCase.model_validate(data)


@dataclass
class Run:
    """One investigation, driven step by step as T10 does."""

    models: FakeModels
    case: RefundCase = field(default_factory=lambda: CASE)
    settings: RunSnapshot = field(default_factory=snapshot)
    handoff: Handoff | None = None
    use_jev: bool = True
    active_ms: int = 0
    # Milliseconds of a step, by the step and its number.
    ms: Callable[[Step, int], int] = lambda _step, _number: 1
    between: Callable[[Conversation], Conversation] = lambda state: state
    steps: list[Step] = field(default_factory=list)
    states: list[Conversation] = field(default_factory=list)

    def go(self) -> Outcome:
        """Run to the outcome."""
        models = cast(ModelAccess, self.models)
        call = make_call(self.settings)
        state = start(
            self.handoff or make_handoff(self.case),
            self.case,
            settings=self.settings,
            active_ms=self.active_ms,
            use_jev=self.use_jev,
        )
        self.states.append(state)
        while (step := next_step(state)) is not None:
            assert state.outcome is None
            assert len(self.steps) < 100, "the investigation does not end"
            state = self.between(state)
            try:
                result = perform(models, call, state, case=self.case)
            except ModelError as error:
                result = failed(error)
            elapsed = self.ms(step, len(self.steps))
            self.steps.append(step)
            state = advance(state, result, settings=self.settings, elapsed_ms=elapsed)
            self.states.append(state)
        assert state.outcome is not None
        return state.outcome

    @property
    def kinds(self) -> list[str]:
        """The kinds of the steps taken."""
        return [step.kind for step in self.steps]


def names(events: tuple[GuardrailEvent, ...]) -> list[str]:
    """Events as `place/rule/action`."""
    return [f"{e.place}/{e.rule}/{e.action}" for e in events]


def dumped(value: Any) -> Any:  # noqa: ANN401 - any JSON
    """A model as the JSON a reader gets."""
    return json.loads(value.model_dump_json())
