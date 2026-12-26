"""The synthetic input records: fields, strictness and validation."""

import json
from datetime import date

import pytest
from pydantic import BaseModel, ValidationError
from t03_support import AS_OF, DUE, SETTLED, chargeback, linked, make_case, refund

from recon.domain import Note
from recon.facts import (
    Booking,
    Chargeback,
    FareRules,
    LinkedBooking,
    Payment,
    Refund,
    RefundCase,
    Settlement,
)

TOMORROW = date(2026, 5, 11)

FULL = make_case(
    chargebacks=(chargeback(1, 5_000),), linked_bookings=(linked(2, 100),), notes=("Γεια σας",)
)


# The whole list of fields, so that one naming the answer cannot be added unnoticed.
@pytest.mark.parametrize(
    ("model", "fields"),
    [
        (Booking, {"cancelled_on"}),
        (Payment, {"amount_cents", "paid_on"}),
        (FareRules, {"cancellation_fee_cents"}),
        (Refund, {"amount_cents", "refunded_on"}),
        (Settlement, {"expected_cents", "settled_cents", "settled_on", "due_on"}),
        (Chargeback, {"amount_cents", "opened_on"}),
        (LinkedBooking, {"refund_outstanding_cents"}),
    ],
)
def test_record_fields(model: type[BaseModel], fields: set[str]) -> None:
    assert set(model.model_fields) == fields | {"id", "reference_text"}
    assert model.model_fields["reference_text"].default == ""


def test_case_fields() -> None:
    assert set(RefundCase.model_fields) == {
        "id",
        "as_of",
        "booking",
        "payment",
        "fare_rules",
        "refunds",
        "settlement",
        "chargebacks",
        "linked_bookings",
        "notes",
    }


def test_optional_parts_default_to_none_at_all() -> None:
    case = RefundCase(
        id="case-1",
        as_of=AS_OF,
        booking=FULL.booking,
        payment=FULL.payment,
        fare_rules=FULL.fare_rules,
        settlement=FULL.settlement,
    )
    assert (case.refunds, case.chargebacks, case.linked_bookings, case.notes) == ((), (), (), ())


def test_json_round_trip() -> None:
    text = FULL.model_dump_json()
    assert RefundCase.model_validate_json(text) == FULL
    assert RefundCase.model_validate(json.loads(text)) == FULL
    assert json.loads(text)["settlement"]["due_on"] == "2026-05-01"


def parts() -> list[BaseModel]:
    """The full case and one of each record."""
    return [
        FULL,
        FULL.booking,
        FULL.payment,
        FULL.fare_rules,
        FULL.refunds[0],
        FULL.settlement,
        FULL.chargebacks[0],
        FULL.linked_bookings[0],
    ]


@pytest.mark.parametrize("model", parts(), ids=lambda model: type(model).__name__)
def test_records_are_frozen_and_reject_unknown_fields(model: BaseModel) -> None:
    with pytest.raises(ValidationError, match="frozen"):
        model.id = "other"  # type: ignore[attr-defined]
    with pytest.raises(ValidationError, match="cancelled_by"):
        type(model).model_validate({**model.model_dump(), "cancelled_by": "airline"})


CENTS_FIELDS = [
    (FULL.payment, "amount_cents", 1),
    (FULL.fare_rules, "cancellation_fee_cents", 0),
    (FULL.refunds[0], "amount_cents", 1),
    (FULL.settlement, "expected_cents", 0),
    (FULL.settlement, "settled_cents", 1),
    (FULL.chargebacks[0], "amount_cents", 1),
    (FULL.linked_bookings[0], "refund_outstanding_cents", 0),
]


@pytest.mark.parametrize(("model", "field", "lowest"), CENTS_FIELDS)
def test_cents_are_strict_and_have_a_lowest_value(
    model: BaseModel, field: str, lowest: int
) -> None:
    data = model.model_dump()
    assert getattr(type(model).model_validate({**data, field: lowest}), field) == lowest
    for bad in (-1, 5.0, "5", True, None):
        with pytest.raises(ValidationError, match=field):
            type(model).model_validate({**data, field: bad})


@pytest.mark.parametrize("model", [FULL.payment, FULL.refunds[0], FULL.chargebacks[0]])
def test_a_movement_of_zero_cents_is_not_a_record(model: BaseModel) -> None:
    with pytest.raises(ValidationError, match="amount_cents"):
        type(model).model_validate({**model.model_dump(), "amount_cents": 0})


@pytest.mark.parametrize(("settled", "settled_on"), [(100, None), (0, SETTLED)])
def test_settled_amount_and_date_come_together(settled: int, settled_on: date | None) -> None:
    with pytest.raises(ValidationError, match="settled_on"):
        Settlement(
            id="settlement-1",
            expected_cents=100,
            settled_cents=settled,
            settled_on=settled_on,
            due_on=DUE,
        )


def rebuilt(**changes: object) -> RefundCase:
    """The full case, validated again with some parts replaced."""
    return RefundCase.model_validate({**FULL.model_dump(), **changes})


@pytest.mark.parametrize(
    "changes",
    [
        pytest.param({"refunds": (refund(1, 100), refund(1, 200))}, id="two-refunds"),
        pytest.param({"linked_bookings": (linked(1, 100),)}, id="linked-to-itself"),
        pytest.param({"notes": (Note(id="refund-1", text="x"),)}, id="note-and-record"),
    ],
)
def test_ids_are_unique_in_a_case(changes: dict[str, object]) -> None:
    with pytest.raises(ValidationError, match=r"booking-1|refund-1"):
        rebuilt(**changes)


def test_fee_is_at_most_the_payment() -> None:
    assert make_case(fee=20_000).fare_rules.cancellation_fee_cents == 20_000
    with pytest.raises(ValidationError, match="cancellation_fee_cents"):
        make_case(fee=20_001)


def test_chargebacks_are_at_most_the_payment() -> None:
    allowed = make_case(chargebacks=(chargeback(1, 15_000), chargeback(2, 5_000)))
    assert len(allowed.chargebacks) == 2
    with pytest.raises(ValidationError, match="chargebacks"):
        make_case(chargebacks=(chargeback(1, 15_000), chargeback(2, 5_001)))


@pytest.mark.parametrize(
    ("part", "field"),
    [
        ("booking", "cancelled_on"),
        ("payment", "paid_on"),
        ("refunds", "refunded_on"),
        ("settlement", "settled_on"),
        ("chargebacks", "opened_on"),
    ],
)
def test_events_are_not_later_than_as_of(part: str, field: str) -> None:
    data = FULL.model_dump()

    def moved(day: date) -> object:
        old = data[part]
        return ({**old[0], field: day},) if isinstance(old, tuple) else {**old, field: day}

    assert rebuilt(**{part: moved(AS_OF)}).as_of == AS_OF
    with pytest.raises(ValidationError, match=field):
        rebuilt(**{part: moved(TOMORROW)})
