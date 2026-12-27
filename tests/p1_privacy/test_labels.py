"""The labels of the development texts. These tests need no code of P1."""

import json
from pathlib import Path

from p1_labels import NAME_WORDS, OTHER_CAPITALISED, WORD, is_initial

DEVELOPMENT = Path(__file__).resolve().parents[2] / "data" / "cases" / "development.jsonl"


def _texts() -> list[str]:
    """Every note and reference text of the development cases that is not empty, with repeats."""
    texts = []
    for line in DEVELOPMENT.read_text(encoding="utf-8").splitlines():
        case = json.loads(line)
        for value in case.values():
            for item in value if isinstance(value, list) else [value]:
                if isinstance(item, dict):
                    texts.append(item.get("text", item.get("reference_text", "")))
    return [text for text in texts if text]


def test_every_label_is_in_the_texts_and_nothing_else_is_capitalised() -> None:
    words = {m[0] for text in _texts() for m in WORD.finditer(text)}
    assert words >= NAME_WORDS
    assert {w for w in words - NAME_WORDS if w[0].isupper()} == OTHER_CAPITALISED


def test_the_labels_give_the_counts_of_the_spec() -> None:
    distinct = set(_texts())
    assert len(distinct) == 122
    assert sum(m[0] in NAME_WORDS for t in distinct for m in WORD.finditer(t)) == 173
    assert sum(m[0] in NAME_WORDS for t in _texts() for m in WORD.finditer(t)) == 357


def test_only_two_writers_sign_with_an_initial() -> None:
    initials = {
        text[m.start() : m.start() + 4]
        for text in _texts()
        for m in WORD.finditer(text)
        if is_initial(text, m)
    }
    assert initials == {"H. S", "J. P"}
