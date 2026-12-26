"""`recon.guardrails`: what may enter, and what the two tools give back."""

import json
import unicodedata

import pytest
from t08_support import CASE, LINKED_IDS, OWN_IDS, names, text_of, with_text

from recon.config import Limits
from recon.domain import Note
from recon.facts import RefundCase
from recon.guardrails import TOOLS, check_input, clean_text, run_tool
from recon.system1 import shown_records

LIMITS = Limits()


def with_notes(*texts: str) -> RefundCase:
    """`CASE` with other notes."""
    notes = tuple(Note(id=f"note-{i}", text=text) for i, text in enumerate(texts, 1))
    return CASE.model_copy(update={"notes": notes})


# Input


@pytest.mark.parametrize(
    ("texts", "rules"),
    [
        (["x"] * 20, []),
        (["x"] * 21, ["max_notes"]),
        (["x" * 5_000, "y" * 3_000], []),
        (["x" * 5_000, "y" * 3_001], ["max_note_chars"]),
        (["Ω" * 8_000], []),  # characters, not bytes
        (["x" * 400] * 21, ["max_notes", "max_note_chars"]),
    ],
)
def test_notes_are_limited_by_number_and_length(texts: list[str], rules: list[str]) -> None:
    checked = check_input(with_notes(*texts), limits=LIMITS)
    assert sorted(names(checked.events)) == sorted(f"input/{rule}/stopped" for rule in rules)
    assert checked.cause == ("input_limit" if rules else None)
    assert checked.case == with_notes(*texts)


def test_input_limits_come_from_the_settings() -> None:
    limits = Limits(max_notes=2, max_note_chars=5)
    assert check_input(with_notes("ab", "cde"), limits=limits).cause is None
    assert check_input(with_notes("ab", "cdef"), limits=limits).cause == "input_limit"
    assert check_input(with_notes("a", "b", "c"), limits=limits).cause == "input_limit"


def test_control_characters_are_removed_from_notes() -> None:
    checked = check_input(with_notes("a\x00b\x1b[0m\r\n\tc", "clean", "d\u202ee"), limits=LIMITS)
    assert [note.text for note in checked.case.notes] == ["ab[0m\n\tc", "clean", "de"]
    assert checked.cause is None
    assert names(checked.events) == ["input/control_characters/removed"]
    assert checked.case.model_copy(update={"notes": CASE.notes}) == CASE


def test_length_is_counted_after_cleaning() -> None:
    checked = check_input(with_notes("x" * 8_000 + "\x00"), limits=LIMITS)
    assert checked.cause is None


def test_only_control_format_and_surrogate_characters_are_removed() -> None:
    every = "".join(map(chr, range(0x11_0000)))
    expected = "".join(
        c for c in every if c in "\n\t" or unicodedata.category(c) not in ("Cc", "Cf", "Cs")
    )
    assert clean_text(every) == expected


# Tools


def test_the_two_tools_are_described_and_take_one_id() -> None:
    functions = {tool["function"]["name"]: tool["function"] for tool in TOOLS}
    assert len(TOOLS) == 2
    assert all(tool["type"] == "function" for tool in TOOLS)
    for name, parameter in (("get_record", "record_id"), ("get_linked_booking", "booking_id")):
        assert functions[name]["description"].strip()
        schema = functions[name]["parameters"]
        assert schema["type"] == "object"
        assert schema["additionalProperties"] is False
        assert schema["required"] == [parameter]
        assert schema["properties"].keys() == {parameter}
        assert schema["properties"][parameter]["type"] == "string"


def shown(record_id: str) -> dict[str, object]:
    """The entry that both systems see for a record."""
    entries: list[dict[str, object]] = []
    for value in shown_records(CASE).values():
        entries += value if isinstance(value, list) else [value] if isinstance(value, dict) else []
    return next(entry for entry in entries if entry["id"] == record_id)


@pytest.mark.parametrize(
    ("tool", "key", "record_id"),
    [("get_record", "record_id", i) for i in OWN_IDS]
    + [("get_linked_booking", "booking_id", i) for i in LINKED_IDS],
)
def test_a_tool_returns_the_record_with_its_reference_text(
    tool: str, key: str, record_id: str
) -> None:
    result = run_tool(CASE, tool, json.dumps({key: record_id}), limits=LIMITS)
    assert result.status == "ok"
    assert result.record == shown(record_id)
    assert result.reference_text == text_of(record_id)
    assert (result.cut, result.cleaned) == (False, False)


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("get_record", {"record_id": "booking-2"}),
        ("get_linked_booking", {"booking_id": "refund-1"}),
        ("get_linked_booking", {"booking_id": "booking-1"}),
    ],
)
def test_the_wrong_one_of_the_two_tools_gives_nothing(tool: str, arguments: object) -> None:
    result = run_tool(CASE, tool, json.dumps(arguments), limits=LIMITS)
    assert (result.status, result.record, result.reference_text) == ("wrong_tool", None, None)


UNLINKED = [
    "booking-9",  # exists nowhere in this case
    "case-marker",
    "note-1",
    "as_of",
    "linked_bookings",
    "booking",
    "*",
    "%",
    "booking-2 OR 1=1",
    "booking-1,booking-9",
    "../booking-9",
    " booking-1",
    "booking-1\n",
    "BOOKING-1",
    "booking\u20111",
    "booking-1\u200b",
    "booking-1\x00",
    "\ud800",
    "x" * 100_000,
]


@pytest.mark.parametrize("tool", ["get_record", "get_linked_booking"])
@pytest.mark.parametrize("record_id", UNLINKED, ids=range(len(UNLINKED)))
def test_an_id_must_be_exactly_a_record_of_the_case(tool: str, record_id: str) -> None:
    key = "record_id" if tool == "get_record" else "booking_id"
    result = run_tool(CASE, tool, json.dumps({key: record_id}), limits=LIMITS)
    assert (result.status, result.record, result.reference_text) == ("unlinked_record", None, None)


INVALID = [
    "",
    "null",
    "[]",
    '"refund-1"',
    "refund-1",
    "{}",
    '{"record_id": ""}',
    '{"record_id": null}',
    '{"record_id": 1}',
    '{"record_id": true}',
    '{"record_id": ["refund-1"]}',
    '{"record_id": {"id": "refund-1"}}',
    '{"booking_id": "refund-1"}',
    '{"record_id": "refund-1", "case_id": "case-2"}',
    '{"record_id": "refund-1"',
    '{"record_id": "refund-1"} {}',
    '{"record_id": NaN}',
    "[" * 200_000,  # RecursionError, not a ValueError
    "1" * 5_000,  # too many digits for int()
]


@pytest.mark.parametrize("arguments", INVALID, ids=range(len(INVALID)))
def test_arguments_must_be_one_key_with_a_text(arguments: str) -> None:
    result = run_tool(CASE, "get_record", arguments, limits=LIMITS)
    assert result.status == "invalid_arguments"
    assert (result.record, result.reference_text) == (None, None)


@pytest.mark.parametrize("name", ["", "GET_RECORD", "get_record ", "post_refund", "__class__"])
def test_no_other_tool_exists(name: str) -> None:
    result = run_tool(CASE, name, '{"record_id": "refund-1"}', limits=LIMITS)
    assert (result.status, result.record, result.reference_text) == ("unknown_tool", None, None)


@pytest.mark.parametrize(
    ("text", "given", "cut", "cleaned"),
    [
        ("Ω" * 4_000, "Ω" * 4_000, False, False),
        ("Ω" * 4_000 + "!", "Ω" * 4_000, True, False),
        ("\x00" + "Ω" * 4_000, "Ω" * 4_000, False, True),
        ("a\u202eb\x07", "ab", False, True),
        ("", "", False, False),
    ],
)
def test_reference_text_is_cleaned_and_then_cut(
    text: str, given: str, cut: bool, cleaned: bool
) -> None:
    arguments = '{"record_id": "refund-1"}'
    result = run_tool(with_text(text), "get_record", arguments, limits=LIMITS)
    assert (result.reference_text, result.cut, result.cleaned) == (given, cut, cleaned)


def test_the_length_of_a_result_comes_from_the_settings() -> None:
    limits = Limits(tool_result_chars=3)
    result = run_tool(with_text("abcd"), "get_record", '{"record_id": "refund-1"}', limits=limits)
    assert (result.reference_text, result.cut) == ("abc", True)
