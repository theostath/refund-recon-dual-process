"""What may enter a case, and the two read-only tools of System 2 (section 5).

Everything here is pure. A tool sees one case and nothing else. The events are returned to the
caller, which saves them.
"""

import json
import re
import unicodedata
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from recon.config import Limits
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
from recon.system1 import shown_by_id, shown_records

type Record = Booking | Payment | FareRules | Refund | Settlement | Chargeback | LinkedBooking

ToolStatus = Literal["ok", "unknown_tool", "invalid_arguments", "unlinked_record", "wrong_tool"]

VIOLATIONS: frozenset[ToolStatus] = frozenset(
    {"unknown_tool", "invalid_arguments", "unlinked_record"}
)
_REMOVED_CATEGORIES = frozenset({"Cc", "Cf", "Cs"})
_PLACEHOLDER = re.compile(r"(?<![^\W_])(?:PERSON|EMAIL|PHONE|CARD|IBAN)_[0-9]+")
_PARAMETERS = {"get_record": "record_id", "get_linked_booking": "booking_id"}


class _Model(BaseModel):
    """Base of the guardrail types: immutable, and unknown fields are errors."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class GuardrailEvent(_Model):
    """One trip of a guardrail. `detail` never holds free text."""

    place: str
    rule: str
    action: str
    detail: dict[str, str | int] = Field(default_factory=dict)


class InputCheck(_Model):
    """The cleaned case, and why it goes to a person without a model, if it does."""

    case: RefundCase
    cause: Literal["input_limit"] | None
    events: tuple[GuardrailEvent, ...]


class ToolResult(_Model):
    """What a tool gave; the record and the text only with the status `ok`."""

    status: ToolStatus
    record: dict[str, Any] | None = None
    reference_text: str | None = None
    cut: bool = False
    cleaned: bool = False


def _tool(name: str, description: str, parameter_description: str) -> dict[str, Any]:
    """A tool in OpenRouter's format, with its one parameter."""
    parameter = _PARAMETERS[name]
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": {parameter: {"type": "string", "description": parameter_description}},
                "required": [parameter],
                "additionalProperties": False,
            },
        },
    }


TOOLS: tuple[dict[str, Any], ...] = (
    _tool(
        "get_record",
        "Returns one of the case's own records with the free text written on it: the booking, the "
        "payment, the fare rules, the settlement, a refund or a chargeback.",
        "The record's `id`, exactly as in `records`.",
    ),
    _tool(
        "get_linked_booking",
        "Returns a linked booking with the free text written on it.",
        "The `id` of an entry of `records.linked_bookings`, exactly as written there.",
    ),
)


def clean_text(text: str) -> str:
    """`text` without control, format and surrogate characters, except newline and tab."""
    return "".join(
        c for c in text if c in "\n\t" or unicodedata.category(c) not in _REMOVED_CATEGORIES
    )


def check_input(case: RefundCase, *, limits: Limits) -> InputCheck:
    """Clean the notes, then count them and their characters."""
    notes = tuple(n.model_copy(update={"text": clean_text(n.text)}) for n in case.notes)
    events = []
    if notes != case.notes:
        events.append(GuardrailEvent(place="input", rule="control_characters", action="removed"))
    stopped = False
    for rule, count, limit in (
        ("max_notes", len(notes), limits.max_notes),
        ("max_note_chars", sum(len(n.text) for n in notes), limits.max_note_chars),
    ):
        if count > limit:
            stopped = True
            detail: dict[str, str | int] = {"count": count, "limit": limit}
            events.append(GuardrailEvent(place="input", rule=rule, action="stopped", detail=detail))
    return InputCheck(
        case=case.model_copy(update={"notes": notes}),
        cause="input_limit" if stopped else None,
        events=tuple(events),
    )


def records_by_id(case: RefundCase) -> dict[str, Record]:
    """Every record of the case, linked bookings included."""
    records: list[Record] = [
        case.booking,
        case.payment,
        case.fare_rules,
        *case.refunds,
        case.settlement,
        *case.chargebacks,
        *case.linked_bookings,
    ]
    return {record.id: record for record in records}


def _cut(text: str, limit: int) -> str:
    """The start of a text, without a placeholder that the limit falls in.

    The first part of `PERSON_12` would be `PERSON_1`, who is somebody else.
    """
    for found in _PLACEHOLDER.finditer(text):
        if found.start() < limit < found.end():
            return text[: found.start()]
    return text[:limit]


def requested_id(name: str, arguments: str) -> str | None:
    """The ID that a tool call asks for, or None if the tool or its arguments are not valid."""
    try:
        parsed = json.loads(arguments)
    except (ValueError, RecursionError):
        return None
    parameter = _PARAMETERS.get(name)
    if not isinstance(parsed, dict) or parsed.keys() != {parameter}:
        return None
    value = parsed[parameter]
    return value if isinstance(value, str) and value else None


def run_tool(case: RefundCase, name: str, arguments: str, *, limits: Limits) -> ToolResult:
    """Run one tool call. Nothing that a model wrote makes it raise."""
    if name not in _PARAMETERS:
        return ToolResult(status="unknown_tool")
    record_id = requested_id(name, arguments)
    if record_id is None:
        return ToolResult(status="invalid_arguments")
    record = records_by_id(case).get(record_id)
    if record is None:
        return ToolResult(status="unlinked_record")
    if isinstance(record, LinkedBooking) != (name == "get_linked_booking"):
        return ToolResult(status="wrong_tool")
    cleaned = clean_text(record.reference_text)
    given = _cut(cleaned, limits.tool_result_chars)
    return ToolResult(
        status="ok",
        record=shown_by_id(shown_records(case))[record_id],
        reference_text=given,
        cut=given != cleaned,
        cleaned=cleaned != record.reference_text,
    )
