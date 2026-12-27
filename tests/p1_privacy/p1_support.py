"""Cases, a scripted detector, and a way to see which words were replaced."""

import re
import unicodedata
from collections.abc import Collection, Mapping
from datetime import date
from pathlib import Path

import pytest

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
from recon.guardrails import clean_text
from recon.privacy import Reduced, Token, reduce_case

DATA = Path(__file__).resolve().parents[2] / "data" / "cases"
PLACEHOLDER = re.compile(r"(?:PERSON|EMAIL|PHONE|CARD|IBAN)_\d+")

# The shape of the generated cases. The tuples are not in the order in which records are shown, one
# ID looks like a phone number and one has a last part without any digit.
CASE = RefundCase(
    id="case-00288b24",
    as_of=date(2026, 5, 10),
    booking=Booking(id="booking-2c59cd3a", cancelled_on=date(2026, 4, 1)),
    payment=Payment(id="payment-08800639", amount_cents=70_510, paid_on=date(2026, 3, 1)),
    fare_rules=FareRules(id="fare-74c60006", cancellation_fee_cents=4_000),
    refunds=(
        Refund(id="refund-39b9508d", amount_cents=2_000, refunded_on=date(2026, 4, 9)),
        Refund(id="refund-bcdefabc", amount_cents=2_000, refunded_on=date(2026, 4, 7)),
        Refund(id="refund-b471d0e4", amount_cents=1_005, refunded_on=date(2026, 4, 7)),
    ),
    settlement=Settlement(
        id="settlement-564ea711",
        expected_cents=66_510,
        settled_cents=60_000,
        settled_on=date(2026, 4, 20),
        due_on=date(2026, 5, 1),
    ),
    chargebacks=(
        Chargeback(id="chargeback-f398b23f", amount_cents=700, opened_on=date(2026, 5, 3)),
        Chargeback(id="chargeback-00442079", amount_cents=600, opened_on=date(2026, 5, 2)),
    ),
    linked_bookings=(
        LinkedBooking(id="booking-508837bd", refund_outstanding_cents=2_000),
        LinkedBooking(id="booking-17b5682c", refund_outstanding_cents=0),
    ),
)

# The order of `recon.system1.shown_records`: movements by date and then ID, linked bookings by ID.
SHOWN_ORDER = (
    "booking-2c59cd3a",
    "payment-08800639",
    "fare-74c60006",
    "refund-b471d0e4",
    "refund-bcdefabc",
    "refund-39b9508d",
    "settlement-564ea711",
    "chargeback-00442079",
    "chargeback-f398b23f",
    "booking-17b5682c",
    "booking-508837bd",
)


def make_case(*notes: str, references: Mapping[str, str] | None = None) -> RefundCase:
    """`CASE` with these notes, and these reference texts by record ID."""
    texts = references or {}
    data = CASE.model_dump()
    for value in data.values():
        for record in value if isinstance(value, tuple | list) else [value]:
            if isinstance(record, dict) and record["id"] in texts:
                record["reference_text"] = texts[record["id"]]
    data["notes"] = [Note(id=f"note-{i:08x}", text=t).model_dump() for i, t in enumerate(notes, 1)]
    return RefundCase.model_validate(data)


def texts_of(case: RefundCase) -> dict[str, str]:
    """Every free text of a case by the ID of its note or record."""
    records = (
        case.booking,
        case.payment,
        case.fare_rules,
        *case.refunds,
        case.settlement,
        *case.chargebacks,
        *case.linked_bookings,
    )
    return {n.id: n.text for n in case.notes} | {r.id: r.reference_text for r in records}


def ids_of(case: RefundCase) -> list[str]:
    """Every ID of a case."""
    return [case.id, *texts_of(case)]


# What Unicode calls "default ignorable" and `clean_text` keeps (A-2), the blank of braille and the
# characters for private use (A-14).
_IGNORABLE = re.compile(
    "[\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u3164\ufe00-\ufe0f\uffa0\U000e0000-\U000e0fff"
    "\u2800\ue000-\uf8ff\U000f0000-\U0010ffff]"
)


def cleaned(text: str) -> str:
    """The text in which everything is found, by D-1 and A-2."""
    return unicodedata.normalize("NFKC", _IGNORABLE.sub("", clean_text(text)))


def _straight(text: str) -> str:
    """The text as the detector gets it, by A-3."""
    return text.replace("\u2019", "'")


# Cut the way spaCy does it: `Nils's` is two tokens, `O'Brien` one, `Al-Rashid` three, `J.` one.
_TOKEN = re.compile(
    r"['\u2019][sS]\b|[A-Z]\.(?!\w)|[^\W_]+(?:['\u2019](?![sS]\b)[^\W_]+)*|[^\w\s]|_"
)
_TOKEN_WITH_HYPHENS = re.compile(
    r"['\u2019][sS]\b|[A-Z]\.(?!\w)|[^\W_]+(?:[-'\u2019](?![sS]\b)[^\W_]+)*|\S"
)


class Script:
    """A detector that marks the words it is given, in exactly these letters, apostrophes aside.

    `person`, `proper` and `function` are words separated by spaces. In a text that contains one of
    `blind`, it marks function words only: it missed the names there.
    """

    def __init__(
        self,
        person: str = "",
        *,
        proper: str = "",
        function: str = "",
        blind: Collection[str] = (),
        whole_hyphens: bool = False,
    ) -> None:
        self.person = set(_straight(person).split())
        self.proper = set(_straight(proper).split())
        self.function = set(_straight(function).split())
        self.blind = blind
        self.pattern = _TOKEN_WITH_HYPHENS if whole_hyphens else _TOKEN
        self.calls: list[str] = []

    def __call__(self, text: str) -> list[Token]:
        """The tokens of `text`."""
        self.calls.append(text)
        sees = not any(part in text for part in self.blind)
        return [
            Token(
                start=m.start(),
                end=m.end(),
                person=sees and self._in(m[0], self.person),
                proper=sees and self._in(m[0], self.proper),
                function_word=self._in(m[0], self.function),
            )
            for m in self.pattern.finditer(text)
        ]

    @staticmethod
    def _in(word: str, words: set[str]) -> bool:
        return word in words or word.removesuffix(".") in words


NOBODY = Script()


def reduced_texts(detector: Script, *notes: str) -> tuple[list[str], Mapping[str, str]]:
    """The notes after the reduction, and the names."""
    result = reduce_case(make_case(*notes), detector)
    return [note.text for note in result.case.notes], result.names


def reduced_text(detector: Script, text: str) -> str:
    """One note after the reduction."""
    return reduced_texts(detector, text)[0][0]


def replaced_ranges(original: str, reduced: str) -> list[tuple[int, int]]:
    """Which parts of a cleaned text became placeholders. Fails if anything else has changed."""
    pattern = "(.+?)".join(re.escape(part) for part in PLACEHOLDER.split(reduced))
    match = re.fullmatch(pattern, original, re.DOTALL)
    if match is None:
        pytest.fail(f"changed by more than placeholders:\n{original}\n{reduced}")
    return [match.span(group) for group in range(1, pattern.count("(.+?)") + 1)]


def read_cases(split: str) -> list[RefundCase]:
    """The cases of `clear` or `development`. The test split is never opened here."""
    if split not in {"clear", "development"}:
        raise ValueError(split)
    lines = (DATA / f"{split}.jsonl").read_text(encoding="utf-8").splitlines()
    return [RefundCase.model_validate_json(line) for line in lines]


def all_words_gone(result: Reduced, words: str) -> bool:
    """Whether none of the words is left in any text, in any case of letters."""
    everything = "\n".join(texts_of(result.case).values()).casefold()
    return not any(word.casefold() in everything for word in words.split())
