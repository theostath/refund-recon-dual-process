"""Shortcuts a model or a baseline could take: IDs, order, and the look of the notes."""

from collections import Counter, defaultdict
from collections.abc import Callable, Hashable
from itertools import pairwise

import pytest
from t04_reference import rules
from t04_support import Item, notes_key, pick, read_cases, records_key


def note_words(item: Item) -> int:
    """Words in all notes of a case."""
    return sum(len(note.text.split()) for note in item.case.notes)


def commonest(items: list[Item], key: Callable[[Item], Hashable]) -> dict[Hashable, str]:
    """The most common true type for each key; a tie goes to the first name."""
    counts: dict[Hashable, Counter[str]] = defaultdict(Counter)
    for item in items:
        counts[key(item)][item.truth.type] += 1
    return {k: min(c, key=lambda kind: (-c[kind], kind)) for k, c in counts.items()}


def test_ids_of_the_three_files_are_mixed() -> None:
    owner = {
        case.id: split for split in ("clear", "development", "test") for case in read_cases(split)
    }
    order = [owner[i] for i in sorted(owner)]
    same = sum(a == b for a, b in pairwise(order))
    # By chance 39%.
    assert same / (len(order) - 1) <= 0.55


def test_neighbours_in_a_file_rarely_belong_together(items: list[Item]) -> None:
    pairs = list(pairwise(items))
    related = sum(
        records_key(a) == records_key(b) or notes_key(a) == notes_key(b) for a, b in pairs
    )
    assert related / len(pairs) <= 0.1


def test_the_truth_has_no_fixed_place_in_the_list_of_candidates(items: list[Item]) -> None:
    places: Counter[int] = Counter()
    for item in items:
        ids = [c.id for c in item.facts.candidates]
        place = ids.index(item.truth.candidate_id)
        # Counted from the front, and from the back as -1, -2, ...
        places.update([place, place - len(ids)])
    assert max(places.values()) / len(items) <= 0.5


@pytest.mark.parametrize("digit", [5, 6, 11, 12])
def test_an_id_digit_does_not_predict_the_type(
    digit: int, development: list[Item], test_set: list[Item]
) -> None:
    table = commonest(development, lambda i: i.case.id[digit])
    right = sum(table.get(i.case.id[digit]) == i.truth.type for i in test_set)
    assert right / len(test_set) <= 0.35


def test_the_position_in_the_file_does_not_predict_the_type(
    development: list[Item], test_set: list[Item]
) -> None:
    def tenths(items: list[Item]) -> dict[str, int]:
        """The tenth of the file that each case is in."""
        return {item.case.id: 10 * n // len(items) for n, item in enumerate(items)}

    learned, applied = tenths(development), tenths(test_set)
    table = commonest(development, lambda i: learned[i.case.id])
    right = sum(table[applied[i.case.id]] == i.truth.type for i in test_set)
    assert right / len(test_set) <= 0.35


LOOKS: dict[str, Callable[[Item], Hashable]] = {
    "number of notes": lambda i: len(i.case.notes),
    "length in tens of words": lambda i: note_words(i) // 10,
    "length in twenties of words": lambda i: note_words(i) // 20,
    "longest note": lambda i: max(len(n.text.split()) for n in i.case.notes) // 10,
    "digits": lambda i: any(c.isdigit() for n in i.case.notes for c in n.text),
    "punctuation": lambda i: frozenset(c for n in i.case.notes for c in n.text if c in "!?:;\"'"),
}


@pytest.mark.parametrize("look", LOOKS)
def test_feasible_types_and_the_look_of_the_notes_do_not_give_the_answer(
    look: str, development: list[Item], test_set: list[Item]
) -> None:
    def key(item: Item) -> Hashable:
        """What this shortcut sees."""
        return frozenset(c.type for c in item.facts.candidates), LOOKS[look](item)

    table = commonest(development, key)
    right = 0
    for item in test_set:
        guess = table.get(key(item))
        feasible = {c.type for c in item.facts.candidates}
        chosen = pick(item.facts, guess) if guess in feasible else rules(item.facts)
        right += chosen == item.truth.candidate_id
    assert right <= 25
