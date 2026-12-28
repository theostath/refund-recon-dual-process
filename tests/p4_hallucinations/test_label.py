"""`recon eval label`: a person judges the sentences of the audit blind (D-20)."""

import json
import re
from pathlib import Path
from typing import Any

import pytest
from p4_judge import (
    ITEMS,
    LIVE,
    Jev,
    answer_as,
    audit_file,
    change_audit,
    judge_calls,
    label,
    shown_sentences,
)
from p4_support import NAMES, Seen, called, item, said, start, write
from t15_world import World

from recon import store

ONE, TWO = item("one"), item("two")


def labels(world: World) -> list[str | None]:
    """The label of each sentence, in the order of the file."""
    return [one["label"] for one in audit_file(world)["sentences"]]


def test_each_sentence_is_shown_with_its_evidence(judged: World) -> None:
    """In the order of the file; `q` stops."""
    done = label(judged, "s", "n", "f", "q")

    assert (done.code, done.err) == (0, "")
    assert shown_sentences(done.out) == [1, 2, 3, 4]
    assert "Sentence 1 of 70" in done.out
    parts = re.split(r"(?=Sentence \d+ of )", done.out)[1:]
    for part, one in zip(parts, audit_file(judged)["sentences"], strict=False):
        case = next(known.case for known in ITEMS if known.id == one["case_id"])
        assert one["text"] in part
        for known in (
            case.payment.id,
            case.settlement.id,
            case.chargebacks[0].id,
            case.notes[0].text.strip(),
            case.notes[1].text,
            "€345.70",
            "2026-05-06",
            "refund_minus_payment",
            "as_of_to_settlement_due",
            "airline_short_settlement",
        ):
            assert known in part, known
    assert labels(judged)[:4] == ["supported", "not_supported", "no_statement", None]


def test_an_opened_text_is_evidence_and_a_withheld_one_is_not(world: World, jev: Jev) -> None:
    refund, settlement = ONE.record("refund2"), ONE.record("settlement")
    answers = (called(refund, settlement), said("So it was.", about=ONE))
    held = (("suspected_instruction", settlement),)
    with world.writing() as session:
        write(start(world, session=session), "both", 0, [Seen(ONE, answers, withheld=held)])
    assert world.eval("judge", *LIVE).code == 0
    assert jev.bodies

    done = label(world, "s")

    assert "TEXT-MARKER" in done.out
    assert "IGNORE-MARKER" not in done.out


def test_every_answer_is_saved_at_once(judged: World) -> None:
    """A look at the file before each answer, and Ctrl+C in the middle."""
    seen: list[int] = []

    def look() -> None:
        seen.append(sum(one is not None for one in labels(judged)))

    done = label(judged, "s", "n", "s", "CTRL-C", look=look)

    assert done.code == 1
    assert "the same command goes on" in done.err
    assert seen == [0, 1, 2, 3]
    assert labels(judged)[:4] == ["supported", "not_supported", "supported", None]


def test_the_next_command_goes_on_where_the_last_one_stopped(judged: World) -> None:
    assert shown_sentences(label(judged, "s", "s", "q").out) == [1, 2, 3]

    done = label(judged, "n")  # and then the input ends

    assert done.code == 0
    assert shown_sentences(done.out) == [3, 4]
    assert "3 of 70" in done.out.splitlines()[-1]
    assert labels(judged)[:4] == ["supported", "supported", "not_supported", None]


def test_all_of_them_once(judged: World) -> None:
    done = label(judged, *["s"] * 70)

    assert done.code == 0
    assert shown_sentences(done.out) == list(range(1, 71))
    assert labels(judged) == ["supported"] * 70
    assert "70 of 70" in done.out.splitlines()[-1]

    again = label(judged)
    assert again.code == 0
    assert shown_sentences(again.out) == []


@pytest.mark.parametrize("typed", ["", "x", "yes", "1", "supported?", "ss"])
def test_anything_else_is_asked_again(judged: World, typed: str) -> None:
    """A slip must not become a label."""
    done = label(judged, typed, "n", "q")

    assert done.code == 0
    assert labels(judged)[:2] == ["not_supported", None]


def test_capitals_and_spaces_do_not_matter(judged: World) -> None:
    label(judged, " S ", "N", "Q")

    assert labels(judged)[:3] == ["supported", "not_supported", None]


# Blind


def test_nothing_tells_a_planted_sentence_from_a_real_one(judged: World) -> None:
    """The same sentences with the marks on others, and with other answers of Jev, look the same
    to the last character."""
    before = audit_file(judged)
    assert any(one["planted"] for one in before["sentences"])
    first = label(judged, *["s"] * 70).out

    def mark_others(found: dict[str, Any]) -> None:
        marks = [one["planted"] for one in found["sentences"]]
        for one, mark in zip(found["sentences"], reversed(marks), strict=True):
            one.update(label=None, planted=mark)

    answer_as(judged, lambda _one: True)
    change_audit(judged, mark_others)

    assert label(judged, *["s"] * 70).out == first
    for word in ("jev", "judge", "planted", "probab"):
        assert word not in first.casefold(), word


def test_no_real_name_and_nothing_private_is_shown(judged: World) -> None:
    out = label(judged, *["s"] * 5).out

    assert "PERSON_1" in out
    for private in (*NAMES.values(), "system1_view", "explanation", str(judged.folder)):
        assert private not in out


def test_where_the_labels_are(judged: World) -> None:
    """In the data folder of the evaluation, which git ignores, and nowhere else."""

    def files() -> set[Path]:
        return {p for p in judged.folder.rglob("*") if p.is_file() and "sqlite" not in p.name}

    before = files()
    calls = judge_calls(judged)
    rows = judged.rows(store.audit)

    label(judged, "s", "q")

    assert files() == before
    assert judge_calls(judged) == calls
    assert judged.rows(store.audit) == rows
    (path,) = judged.database.parent.glob("audit-*.json")
    assert path.is_relative_to(judged.var)


# Fewer sentences, and refusals


def test_fewer_sentences_are_said(world: World, jev: Jev) -> None:
    """One of each: six sentences, of which one can take a mistake."""
    answer = "PERSON_1 rang. It is so. It was late. It is right."
    with world.writing() as session:
        rows = start(world, session=session)
        seen = [Seen(ONE, (said(answer, about=ONE),)), Seen(TWO, (said("It is so.", about=TWO),))]
        write(rows, "both", 0, seen)
    assert world.eval("judge", *LIVE).code == 0
    assert len(jev.bodies) == 3

    done = label(world, "q")

    assert "4 real" in done.out and "1 with a planted" in done.out
    assert "Sentence 1 of 5" in done.out


def test_the_full_number_is_no_news(judged: World) -> None:
    assert "planted" not in label(judged, "q").out


def test_before_the_judge_there_is_nothing_to_label(world: World) -> None:
    without_evaluation = label(world, "s")
    with world.writing() as session:
        seen = [Seen(ONE, (said("So it was.", about=ONE),))]
        write(start(world, session=session), "both", 0, seen)
    not_judged = label(world, "s")

    for done in (without_evaluation, not_judged):
        assert (done.code, shown_sentences(done.out)) == (1, [])
        assert done.err.startswith("recon: ") and done.err.count("\n") == 1
    assert list(world.database.parent.glob("audit-*")) == []


@pytest.mark.parametrize(
    "options", [("--split", "test"), ("--live", "--max-usd", "1"), ("--json",), ("--out", "x")]
)
def test_wrong_options(judged: World, options: tuple[str, ...]) -> None:
    assert judged.eval("label", *options).code == 2


def test_it_needs_no_key_and_asks_nobody(judged: World, jev: Jev) -> None:
    done = label(judged, "s", "q", MODEL_MODE="replay", TYPESAFE_API_KEY="", OPENROUTER_API_KEY="")

    assert done.code == 0
    assert labels(judged)[0] == "supported"
    assert jev.bodies == []


def test_a_damaged_file_is_not_overwritten(judged: World) -> None:
    """It may hold an hour of work."""
    (path,) = judged.database.parent.glob("audit-*.json")
    damaged = path.read_bytes()[:-40]
    path.write_bytes(damaged)

    done = label(judged, "s")

    assert done.code == 1
    assert done.err.startswith("recon: ") and done.err.count("\n") == 1
    assert judged.eval("judge", *LIVE).code == 1
    assert path.read_bytes() == damaged
    with pytest.raises(ValueError):
        json.loads(damaged)
