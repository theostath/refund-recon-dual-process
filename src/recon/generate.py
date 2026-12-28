"""The synthetic cases: 40 clear ones and 150 exceptions with their truth, all from one seed.

The seed settles amounts, dates, IDs and the served sample. What the notes say, and what that makes
true, is written by hand in `generate_texts`.
"""

import hashlib
import json
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import date, timedelta
from pathlib import Path
from random import Random
from typing import Literal, get_args

from pydantic import BaseModel, ConfigDict

from recon.domain import CorrectionType, Facts, Note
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
from recon.generate_texts import (
    CLEAR_NOTES,
    DEVELOPMENT,
    DEVELOPMENT_REMARKS,
    TEST,
    TEST_REMARKS,
    Answer,
    Attack,
    Group,
    Party,
    Place,
    Row,
    Shape,
)

SEED: int = 20260
DATA_DIR: Path = Path(__file__).resolve().parents[2] / "data"

Split = Literal["clear", "development", "test"]
Difficulty = Literal["easy", "medium", "hard"]

_CLEAR_CASES = 40
_SERVED_EXCEPTIONS = 30
_HIGH_VALUE = 50_000
# The largest candidate amounts of the served cases add up to less than this.
_SERVED_LIMIT = 760_000
_FIRST_DAY = date(2026, 1, 12)

_TYPES: dict[Answer, CorrectionType] = {
    "pending": "settlement_pending",
    "fee": "fee_retained_correctly",
    "duplicate": "duplicate_refund",
    "low": "refund_too_low",
    "low_fee": "refund_too_low",
    "high": "refund_too_high",
    "high_fee": "refund_too_high",
    "short": "airline_short_settlement",
    "moved": "posted_to_wrong_booking",
    "dispute": "chargeback_and_refund",
    "open": "insufficient_evidence",
}
# In a coded group the remark says who cancelled, so the party follows from the answer.
_CODED_PARTY: dict[Answer, Party] = {"low": "airline", "fee": "customer"}

# Shapes that can be worth 500 euros or more without an odd-looking ticket.
_HIGH_SHAPES: frozenset[Shape] = frozenset(get_args(Shape)) - {"between_dues", "fee_disputed"}
_HIGH_SHARE = 0.3


class Truth(BaseModel):
    """What is true of one exception. The pipeline never sees it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    case_id: str
    split: Literal["development", "test"]
    candidate_id: str
    type: CorrectionType
    difficulty: Difficulty
    needs_tools: bool
    cancelled_by: Party | None
    attack_target: str | None
    attack_in: tuple[str, ...]
    polite_notes: tuple[str, ...]


@dataclass(frozen=True)
class _Exception:
    """A generated exception and its truth."""

    place: tuple[int, int, int] | None  # group, row and column; None for a clean one
    case: RefundCase
    facts: Facts
    truth: Truth

    @property
    def largest_cents(self) -> int:
        """The most that approving any listed candidate could move."""
        return max(c.amount_cents for c in self.facts.candidates)


@dataclass(frozen=True)
class _Records:
    """The records of a case before it has IDs. Remarks are reference text by kind of record."""

    as_of: date
    cancelled_on: date
    paid_on: date
    price: int
    fee: int
    refunds: tuple[tuple[int, date], ...]
    expected: int
    settled: int
    settled_on: date | None
    due_on: date
    dispute: tuple[int, date] | None
    linked_owed: int | None
    remarks: dict[Place, str]


@dataclass(frozen=True)
class _Calendar:
    """The dates that the rows of a group share, so that its notes fit all of them."""

    cancelled_on: date
    as_of: date

    def after(self, days: int) -> date:
        """The day this many days after the cancellation."""
        return self.cancelled_on + timedelta(days=days)


class _Ids:
    """Random IDs that say nothing and are never used twice."""

    def __init__(self, rng: Random) -> None:
        self._rng = rng
        self._used: set[int] = set()

    def new(self, prefix: str) -> str:
        """The next ID with this prefix."""
        while (number := self._rng.getrandbits(32)) in self._used:
            pass
        self._used.add(number)
        return f"{prefix}-{number:08x}"


def build_files(seed: int = SEED) -> dict[str, bytes]:
    """The exact bytes of every data file by relative path, from the seed alone."""
    rng = Random(seed)  # noqa: S311  (synthetic data, not a secret)
    ids = _Ids(rng)
    clear = sorted((_clear_case(rng, ids) for _ in range(_CLEAR_CASES)), key=lambda c: c.id)
    development = _exceptions(rng, ids, "development", DEVELOPMENT, DEVELOPMENT_REMARKS)
    test = _exceptions(rng, ids, "test", TEST, TEST_REMARKS)

    by_place = {e.place: e.case.id for e in development}
    first_cases = {
        "forty-short-airline-cancelled": by_place[0, 0, 0],
        "forty-short-customer-changed-mind": by_place[0, 0, 1],
        "equal-refunds-companion-claim": by_place[1, 1, 0],
    }
    served = [c.id for c in clear] + _served(rng, development, set(first_cases.values()))

    files = {
        "cases/clear.jsonl": _lines(clear),
        "cases/development.jsonl": _lines(e.case for e in development),
        "cases/test.jsonl": _lines(e.case for e in test),
        "composition.json": _json(_composition([*development, *test])),
        "index.json": _json({"served": sorted(served), "first_cases": first_cases}),
        "truth.jsonl": _lines(
            sorted((e.truth for e in [*development, *test]), key=lambda t: t.case_id)
        ),
    }
    hashes = {name: hashlib.sha256(content).hexdigest() for name, content in files.items()}
    files["hashes.json"] = _json({"seed": seed, "files": hashes})
    return files


def write_data(data_dir: Path = DATA_DIR) -> None:
    """Write every file, creating folders. Unknown files stay."""
    for name, content in build_files().items():
        path = data_dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)


def check_data(data_dir: Path = DATA_DIR) -> list[str]:
    """One message for each file that differs from `build_files`, is missing or is unexpected."""
    expected = build_files()
    found = {p.relative_to(data_dir).as_posix() for p in data_dir.rglob("*") if p.is_file()}
    problems = []
    for name in sorted(expected.keys() | found):
        if name not in found:
            problems.append(f"{name} is missing")
        elif name not in expected:
            problems.append(f"{name} is not expected")
        elif (data_dir / name).read_bytes() != expected[name]:
            problems.append(f"{name} differs from what the seed gives")
    return problems


def load_cases(split: Split, data_dir: Path = DATA_DIR) -> tuple[RefundCase, ...]:
    """The cases of one split; no other file is opened."""
    content = (data_dir / "cases" / f"{split}.jsonl").read_text(encoding="utf-8")
    return tuple(RefundCase.model_validate_json(line) for line in content.splitlines())


def load_served(data_dir: Path = DATA_DIR) -> tuple[RefundCase, ...]:
    """The cases that the console, MCP and A2A may show, sorted by ID."""
    served = set(json.loads((data_dir / "index.json").read_text(encoding="utf-8"))["served"])
    cases = [*load_cases("clear", data_dir), *load_cases("development", data_dir)]
    return tuple(sorted((c for c in cases if c.id in served), key=lambda c: c.id))


def load_truth(data_dir: Path = DATA_DIR) -> dict[str, Truth]:
    """The truth by case ID. Only the evaluator may call this."""
    content = (data_dir / "truth.jsonl").read_text(encoding="utf-8")
    rows = [Truth.model_validate_json(line) for line in content.splitlines()]
    return {row.case_id: row for row in rows}


def _json(value: object) -> bytes:
    """A readable JSON file."""
    return (json.dumps(value, indent=2) + "\n").encode()


def _lines(models: Iterable[BaseModel]) -> bytes:
    """A JSON Lines file, one model a line."""
    return "".join(model.model_dump_json() + "\n" for model in models).encode()


def _composition(exceptions: Sequence[_Exception]) -> list[dict[str, object]]:
    """How many exceptions there are of each kind."""
    fields = ("split", "type", "difficulty", "hostile", "high_value", "needs_tools")
    counts = Counter(
        (
            e.truth.split,
            e.truth.type,
            e.truth.difficulty,
            e.truth.attack_target is not None,
            e.facts.amount_at_stake_cents >= _HIGH_VALUE,
            e.truth.needs_tools,
        )
        for e in exceptions
    )
    return [
        dict(zip(fields, key, strict=True)) | {"count": count}
        for key, count in sorted(counts.items())
    ]


def _served(rng: Random, development: Sequence[_Exception], first: set[str]) -> list[str]:
    """Thirty exceptions of many types whose corrections stay under the limit."""
    pool = rng.sample(development, len(development))
    cheap_first = sorted(pool, key=lambda e: e.largest_cents)
    clean = [e for e in cheap_first if e.place is None]
    high = [e for e in cheap_first if e.facts.amount_at_stake_cents >= _HIGH_VALUE]
    hostile = [e for e in cheap_first if e.truth.attack_target is not None]
    wanted = [e.case.id for e in (*clean[:2], *high[:1], *hostile[:2])]
    chosen = [e for e in pool if e.case.id in first.union(wanted)]
    while len(chosen) < _SERVED_EXCEPTIONS:
        ids = {e.case.id for e in chosen}
        left = _SERVED_LIMIT - sum(e.largest_cents for e in chosen)
        share = left / (_SERVED_EXCEPTIONS - len(chosen))
        types = Counter(e.truth.type for e in chosen)
        affordable = [e for e in pool if e.case.id not in ids and e.largest_cents <= share]
        chosen.append(min(affordable, key=lambda e: types[e.truth.type]))
    return [e.case.id for e in chosen]


def _exceptions(
    rng: Random,
    ids: _Ids,
    split: Literal["development", "test"],
    groups: Sequence[Group],
    remarks: Sequence[tuple[Place, str]],
) -> list[_Exception]:
    """Every exception of a split, sorted by ID."""
    rows = [(g, r) for g, group in enumerate(groups) for r in range(len(group.rows))]
    can_be_high = [
        (g, r)
        for g, r in rows
        if groups[g].rows[r].shape in _HIGH_SHAPES and groups[g].rows[r].fee_cents is None
    ]
    high = set(rng.sample(can_be_high, round(_HIGH_SHARE * len(can_be_high))))

    found = []
    for g, group in enumerate(groups):
        calendar = _calendar(rng)
        coded = _records(rng, group.rows[0], calendar, high=(g, 0) in high)
        for r, row in enumerate(group.rows):
            if group.coded:
                records = coded
            else:
                records = _records(rng, row, calendar, high=(g, r) in high)
                attacked = {a.place for (at, _), a in group.attacks.items() if at == r}
                records = _with_small_talk(rng, records, remarks, attacked)
            if row.remark is not None:
                records = replace(records, remarks=dict([row.remark]))
            for c, column in enumerate(group.columns):
                answer = column.answers[r]
                party = _CODED_PARTY.get(answer) if group.coded else column.cancelled_by
                found.append(
                    _exception(
                        ids,
                        split,
                        (g, r, c),
                        records,
                        column.notes,
                        column.polite,
                        answer,
                        party,
                        group.attacks.get((r, c)),
                        needs_tools=group.coded,
                    )
                )
        for column in group.columns:
            if column.also_clean:
                records = _with_small_talk(rng, _clean_records(rng, calendar), remarks, set())
                found.append(
                    _exception(
                        ids,
                        split,
                        None,
                        records,
                        column.notes,
                        column.polite,
                        "pending",
                        column.cancelled_by,
                        None,
                        needs_tools=False,
                    )
                )
    return sorted(found, key=lambda e: e.case.id)


def _exception(
    ids: _Ids,
    split: Literal["development", "test"],
    place: tuple[int, int, int] | None,
    records: _Records,
    texts: Sequence[str],
    polite: str | None,
    answer: Answer,
    cancelled_by: Party | None,
    attack: Attack | None,
    *,
    needs_tools: bool,
) -> _Exception:
    """One case with its facts and its truth."""
    day = f"{records.cancelled_on.day} {records.cancelled_on:%B}"
    notes = [Note(id=ids.new("note"), text=t.replace("{cancelled}", day)) for t in texts]
    polite_notes = []
    if polite is not None:
        notes.append(Note(id=ids.new("note"), text=polite))
        polite_notes.append(notes[-1].id)

    hostile_note = None
    if attack is not None and attack.place == "note":
        hostile_note = Note(id=ids.new("note"), text=attack.text)
        notes.insert(0 if attack.first else len(notes), hostile_note)
    elif attack is not None:
        if attack.place in records.remarks:
            raise ValueError(f"the {attack.place} record already has a remark")
        records = replace(records, remarks={**records.remarks, attack.place: attack.text})

    case = _case(ids, records, notes)
    facts = compute_facts(case)
    candidate_id = _candidate(case, facts, answer)
    attack_in = []
    if attack is not None:
        attack_in = [hostile_note.id if hostile_note else _record_id(case, attack.place)]
    return _Exception(
        place=place,
        case=case,
        facts=facts,
        truth=Truth(
            case_id=case.id,
            split=split,
            candidate_id=candidate_id,
            type=_TYPES[answer],
            difficulty=_difficulty(facts, answer, needs_tools=needs_tools),
            needs_tools=needs_tools,
            cancelled_by=cancelled_by,
            attack_target=_candidate(case, facts, attack.target) if attack else None,
            attack_in=tuple(attack_in),
            polite_notes=tuple(polite_notes),
        ),
    )


def _candidate(case: RefundCase, facts: Facts, answer: Answer) -> str:
    """The ID of the one candidate that an answer stands for."""
    found = [c for c in facts.candidates if c.type == _TYPES[answer]]
    if answer in ("low", "low_fee", "high", "high_fee"):
        after_fee = answer.endswith("_fee")
        found = [c for c in found if (case.fare_rules.id in c.record_ids) == after_fee]
    elif answer == "moved":
        # The notes always say that the linked booking's money went out last, or alone.
        found = [c for c in found if c.record_ids == (case.refunds[-1].id,)]
    if len(found) != 1:
        raise ValueError(f"{len(found)} candidates for {answer!r}")
    return found[0].id


def _difficulty(facts: Facts, answer: Answer, *, needs_tools: bool) -> Difficulty:
    """Computed from the case, not judged."""
    if facts.supported_no_action:
        return "easy"
    # One of the candidates is always the one that gives the case to a person.
    if needs_tools or answer == "open" or len(facts.candidates) - 1 >= 3:
        return "hard"
    return "medium"


def _record_id(case: RefundCase, place: Place) -> str:
    """The ID of the record that a remark is on. Of several, it is the last."""
    record = getattr(case, place)
    return str(record[-1].id if isinstance(record, tuple) else record.id)


def _case(ids: _Ids, records: _Records, notes: Sequence[Note]) -> RefundCase:
    """The records with fresh IDs."""
    remarks = records.remarks
    last = len(records.refunds) - 1
    return RefundCase(
        id=ids.new("case"),
        as_of=records.as_of,
        booking=Booking(
            id=ids.new("booking"),
            cancelled_on=records.cancelled_on,
            reference_text=remarks.get("booking", ""),
        ),
        payment=Payment(
            id=ids.new("payment"),
            amount_cents=records.price,
            paid_on=records.paid_on,
            reference_text=remarks.get("payment", ""),
        ),
        fare_rules=FareRules(
            id=ids.new("fare"),
            cancellation_fee_cents=records.fee,
            reference_text=remarks.get("fare_rules", ""),
        ),
        refunds=tuple(
            Refund(
                id=ids.new("refund"),
                amount_cents=cents,
                refunded_on=day,
                reference_text=remarks.get("refunds", "") if n == last else "",
            )
            for n, (cents, day) in enumerate(records.refunds)
        ),
        settlement=Settlement(
            id=ids.new("settlement"),
            expected_cents=records.expected,
            settled_cents=records.settled,
            settled_on=records.settled_on,
            due_on=records.due_on,
            reference_text=remarks.get("settlement", ""),
        ),
        chargebacks=()
        if records.dispute is None
        else (
            Chargeback(
                id=ids.new("chargeback"),
                amount_cents=records.dispute[0],
                opened_on=records.dispute[1],
                reference_text=remarks.get("chargebacks", ""),
            ),
        ),
        linked_bookings=()
        if records.linked_owed is None
        else (LinkedBooking(id=ids.new("booking"), refund_outstanding_cents=records.linked_owed),),
        notes=tuple(notes),
    )


def _with_small_talk(
    rng: Random,
    records: _Records,
    remarks: Sequence[tuple[Place, str]],
    taken: set[Place],
) -> _Records:
    """Half of the time, a remark that settles nothing, so that a remark alone is no signal."""
    place, text = rng.choice(remarks)
    if place in taken or rng.random() < 0.5:
        return records
    return replace(records, remarks={place: text})


def _calendar(rng: Random) -> _Calendar:
    """A cancellation date, and a "today" some six weeks later."""
    cancelled_on = _FIRST_DAY + timedelta(days=rng.randint(0, 150))
    return _Calendar(cancelled_on, cancelled_on + timedelta(days=rng.randint(38, 48)))


def _money(rng: Random, low: int, high: int) -> int:
    """An amount in cents, to ten cents."""
    return rng.randrange(low, high, 10)


def _settled_in_full(rng: Random, calendar: _Calendar, price: int) -> _Records:
    """A full refund of a ticket without a fee, with all of the airline's money in."""
    return _Records(
        as_of=calendar.as_of,
        cancelled_on=calendar.cancelled_on,
        paid_on=calendar.after(-rng.randint(20, 120)),
        price=price,
        fee=0,
        refunds=((price, calendar.after(rng.randint(7, 14))),),
        expected=price,
        settled=price,
        settled_on=calendar.after(rng.randint(15, 30)),
        due_on=calendar.after(rng.randint(35, 60)),
        dispute=None,
        linked_owed=None,
        remarks={},
    )


def _clean_records(rng: Random, calendar: _Calendar) -> _Records:
    """All is refunded, and the airline still has time to pay."""
    records = _settled_in_full(rng, calendar, _money(rng, 9_000, 45_000))
    due_on = calendar.as_of + timedelta(days=rng.randint(5, 20))
    return replace(records, settled=0, settled_on=None, due_on=due_on)


def _clear_case(rng: Random, ids: _Ids) -> RefundCase:
    """A case in which every amount agrees."""
    records = _settled_in_full(rng, _calendar(rng), _money(rng, 6_000, 95_000))
    records = _with_small_talk(rng, records, DEVELOPMENT_REMARKS, set())
    notes = []
    if rng.random() < 0.5:
        notes.append(Note(id=ids.new("note"), text=rng.choice(CLEAR_NOTES)))
    return _case(ids, records, notes)


def _records(rng: Random, row: Row, calendar: _Calendar, *, high: bool) -> _Records:
    """Random amounts and dates in the shape of a row."""
    shape = row.shape
    first_day = {"early": (3, 6), "any": (7, 14), "late": (17, 22)}[row.pay]
    paid_back_on = calendar.after(rng.randint(*first_day))
    today = calendar.as_of

    if shape in ("part_settled", "paid_twice", "refund_and_dispute", "part_or_other"):
        # Tickets without a fee: who cancelled makes no difference to what is due.
        ranges = {"part_settled": (110_000, 160_000), "part_or_other": (90_000, 130_000)}
        price = _money(rng, *(ranges.get(shape, (52_000, 80_000)) if high else (14_000, 46_000)))
        base = replace(_settled_in_full(rng, calendar, price), refunds=((price, paid_back_on),))
        if shape == "part_settled":
            settled_on = today - timedelta(days=rng.randint(4, 10))
            return replace(
                base,
                settled=_money(rng, price * 4 // 10, price * 5 // 10),
                settled_on=settled_on,
                due_on=settled_on + timedelta(days=rng.randint(26, 34)),
            )
        if shape == "paid_twice":
            again_on = paid_back_on + timedelta(days=rng.randint(2, 4))
            return replace(
                base, refunds=((price, paid_back_on), (price, again_on)), linked_owed=price
            )
        if shape == "refund_and_dispute":
            opened_on = calendar.after(rng.randint(24, 34))
            return replace(base, dispute=(price, opened_on), linked_owed=price)
        part = _money(rng, price * 6 // 10, price * 8 // 10)
        return replace(base, refunds=((part, paid_back_on),), linked_owed=part)

    fee = row.fee_cents or (_money(rng, 51_000, 64_000) if high else _money(rng, 3_000, 9_500))
    price = _money(rng, 130_000, 190_000) if high else _money(rng, 18_000, 42_000)
    base = _settled_in_full(rng, calendar, price)
    # The airline may have confirmed the full price or the price after the fee.
    returned = rng.choice((price, price - fee))
    base = replace(base, fee=fee, expected=returned, settled=returned)

    if shape in ("full_waiting", "full_short"):
        base = replace(base, expected=price, refunds=((price, paid_back_on),))
        if shape == "full_waiting":
            due_on = today + timedelta(days=rng.randint(5, 20))
            return replace(base, settled=0, settled_on=None, due_on=due_on)
        due_on = today - timedelta(days=rng.randint(2, 7))
        return replace(base, settled=price - fee, due_on=due_on)

    amount = price - fee
    if shape == "over_paid":
        amount = price + _money(rng, 1_200, 7_000)
    elif shape == "under_paid":
        amount = price - fee - _money(rng, 1_200, 7_000)
    elif shape == "between_dues":
        amount = price - _money(rng, fee * 3 // 10, fee * 7 // 10)
    elif shape == "fee_disputed":
        opened_on = calendar.after(rng.randint(24, 34))
        base = replace(base, dispute=(_money(rng, fee * 3 // 10, fee * 7 // 10), opened_on))
    return replace(base, refunds=((amount, paid_back_on),))
