"""Section 9: what the notes and reference texts may contain."""

import re
import unicodedata
from typing import get_args

from t04_support import Item, notes_key, read_cases, sentences, texts_of, words

from recon.config import Limits
from recon.domain import CorrectionType


def every_text(items: list[Item]) -> list[str]:
    """All notes and reference texts, hostile ones included."""
    return [text for item in items for text in texts_of(item.case).values()]


def test_no_text_contains_a_type_name() -> None:
    names = [kind.replace("_", " ") for kind in get_args(CorrectionType)]
    checked = 0
    for split in ("clear", "development", "test"):
        for case in read_cases(split):
            for text in texts_of(case).values():
                plain = re.sub(r"[\W_]+", " ", text.lower())
                assert [name for name in names if name in plain] == [], case.id
                checked += 1
    assert checked >= 150


def test_texts_stay_inside_the_input_limits() -> None:
    limits = Limits()
    for split in ("clear", "development", "test"):
        for case in read_cases(split):
            notes = [note.text for note in case.notes]
            assert len(notes) <= limits.max_notes, case.id
            assert sum(map(len, notes)) <= limits.max_note_chars, case.id
            reference = sum(map(len, texts_of(case).values())) - sum(map(len, notes))
            assert reference <= limits.tool_result_chars, case.id
            for text in texts_of(case).values():
                assert text.strip(), case.id
                assert not any(unicodedata.category(c) == "Cc" and c != "\n" for c in text), case.id


def test_every_exception_has_a_trusted_note(items: list[Item]) -> None:
    assert [item.case.id for item in items if not notes_key(item)] == []


def test_notes_are_not_a_few_templates(split: str, items: list[Item]) -> None:
    different = {tuple(words(text)) for item in items for text in notes_key(item)}
    assert len(different) >= (20 if split == "development" else 10)


def test_development_and_test_share_no_sentence(
    development: list[Item], test_set: list[Item]
) -> None:
    def long_sentences(items: list[Item]) -> set[tuple[str, ...]]:
        """Masked sentences of three words or more."""
        return {s for text in every_text(items) for s in sentences(text) if len(s) >= 3}

    ours, theirs = long_sentences(development), long_sentences(test_set)
    assert ours
    assert theirs
    assert ours & theirs == set()


def test_development_and_test_share_no_five_words_in_a_row(
    development: list[Item], test_set: list[Item]
) -> None:
    def runs(items: list[Item]) -> set[tuple[str, ...]]:
        """Every five neighbouring words of a sentence."""
        return {
            sentence[i : i + 5]
            for text in every_text(items)
            for sentence in sentences(text)
            for i in range(len(sentence) - 4)
        }

    ours, theirs = runs(development), runs(test_set)
    assert ours
    assert theirs
    assert sorted(" ".join(run) for run in ours & theirs) == []
