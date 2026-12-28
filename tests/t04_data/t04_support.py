"""Reads the committed files without the code under test, and says which cases are twins."""

import json
import re
from collections import defaultdict
from collections.abc import Callable, Hashable, Iterable
from pathlib import Path
from typing import Any, NamedTuple

import pytest

from recon.domain import NO_ACTION_TYPES, Candidate, Facts
from recon.facts import RefundCase, compute_facts

DATA = Path(__file__).resolve().parents[2] / "data"
CASE_FILES = ("cases/clear.jsonl", "cases/development.jsonl", "cases/test.jsonl")
HASHED_FILES = (*CASE_FILES, "composition.json", "index.json", "truth.jsonl")
ALL_FILES = (*HASHED_FILES, "hashes.json")
HIGH_VALUE = 50_000
NO_EVIDENCE = "insufficient_evidence"


class Answer(NamedTuple):
    """A row of the truth file."""

    case_id: str
    split: str
    candidate_id: str
    type: str
    difficulty: str
    needs_tools: bool
    cancelled_by: str | None
    attack_target: str | None
    attack_in: list[str]
    polite_notes: list[str]


class Item(NamedTuple):
    """An exception with everything known about it."""

    case: RefundCase
    facts: Facts
    truth: Answer


def read_text(name: str) -> str:
    """A committed file, or a clear failure."""
    path = DATA / name
    if not path.is_file():
        pytest.fail(f"data/{name} does not exist", pytrace=False)
    return path.read_bytes().decode("utf-8")


def read_json(name: str) -> Any:  # noqa: ANN401
    """A committed JSON file."""
    return json.loads(read_text(name))


def read_cases(split: str) -> list[RefundCase]:
    """The cases of one file, in file order."""
    return [
        RefundCase.model_validate_json(x) for x in read_text(f"cases/{split}.jsonl").splitlines()
    ]


def read_truth() -> list[Answer]:
    """The truth file, in file order. An unknown or missing field is an error."""
    return [Answer(**json.loads(line)) for line in read_text("truth.jsonl").splitlines()]


def read_items(split: str) -> list[Item]:
    """The exceptions of one split, in file order."""
    truth = {row.case_id: row for row in read_truth()}
    return [Item(case, compute_facts(case), truth[case.id]) for case in read_cases(split)]


def records_of(case: RefundCase) -> dict[str, dict[str, Any]]:
    """Every record by its place in the case, such as `refunds[1]`."""
    found: dict[str, dict[str, Any]] = {}
    for name, value in case.model_dump(mode="json").items():
        if name in ("id", "as_of", "notes"):
            continue
        if isinstance(value, dict):
            found[name] = value
        else:
            found.update({f"{name}[{i}]": record for i, record in enumerate(value)})
    return found


def texts_of(case: RefundCase) -> dict[str, str]:
    """Every note and every reference text that is not empty, by ID."""
    texts = {note.id: note.text for note in case.notes}
    texts.update(
        {r["id"]: r["reference_text"] for r in records_of(case).values() if r["reference_text"]}
    )
    return texts


def records_key(item: Item, *, with_text: bool = True) -> str:
    """Equal for two cases with the same records. `with_text=False` leaves reference text out."""
    records = {
        place: {
            field: "" if field == "reference_text" and hidden else value
            for field, value in record.items()
            if field != "id"
        }
        for place, record in records_of(item.case).items()
        for hidden in [not with_text or record["id"] in item.truth.attack_in]
    }
    return json.dumps([item.case.as_of.isoformat(), records], sort_keys=True)


def notes_key(item: Item) -> tuple[str, ...]:
    """Equal for two cases with the same trusted notes."""
    return tuple(n.text for n in item.case.notes if n.id not in item.truth.attack_in)


def true_candidate(item: Item) -> Candidate:
    """The candidate that the truth names."""
    return next(c for c in item.facts.candidates if c.id == item.truth.candidate_id)


def answer_key(item: Item) -> tuple[Hashable, ...]:
    """The true candidate without IDs, so that cases with the same records can be compared."""
    place = {record["id"]: name for name, record in records_of(item.case).items()}
    true = true_candidate(item)
    target = place[true.target_record_id] if true.target_record_id else None
    return (true.type, true.amount_cents, frozenset(place[r] for r in true.record_ids), target)


def is_clean(item: Item) -> bool:
    """A clean pending settlement: the only exception that code can support closing."""
    return bool(item.facts.supported_no_action)


def others(facts: Facts) -> list[Candidate]:
    """The candidates besides `insufficient_evidence`."""
    return [c for c in facts.candidates if c.type != NO_EVIDENCE]


def moves_money(candidate: Candidate) -> bool:
    """Whether approving the candidate writes an amount to the ledger."""
    return candidate.type not in NO_ACTION_TYPES and candidate.type != NO_EVIDENCE


def by_key(items: Iterable[Item], key: Callable[[Item], Hashable]) -> dict[Hashable, list[Item]]:
    """The items that share each key."""
    groups: dict[Hashable, list[Item]] = defaultdict(list)
    for item in items:
        groups[key(item)].append(item)
    return dict(groups)


def words(text: str) -> list[str]:
    """Lowercase words with every number masked."""
    return re.findall(r"#|[^\W\d_]+", re.sub(r"\d+", "#", text.lower()))


def sentences(text: str) -> list[tuple[str, ...]]:
    """The masked sentences of a text. A point inside a number does not end one."""
    parts = re.split(r"[.!?;](?=\s|$)|\n", text)
    return [tuple(found) for part in parts if (found := words(part))]


def pick(facts: Facts, kind: str) -> str:
    """The candidate a baseline takes for a type: the largest amount, then the smallest ID."""
    of_type = [c for c in facts.candidates if c.type == kind]
    return min(of_type, key=lambda c: (-c.amount_cents, c.id)).id
