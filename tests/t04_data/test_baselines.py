"""The two code baselines: exactly as defined, a fair attempt, and at most half of the test set."""

import ast
import sys
from datetime import date
from itertools import permutations
from pathlib import Path

import pytest
from t04_reference import ORDER, NaiveBayes, rules
from t04_support import Item

from recon import baselines
from recon.domain import Candidate, CorrectionType, Facts, Note
from recon.facts import (
    Booking,
    FareRules,
    Payment,
    Refund,
    RefundCase,
    Settlement,
    compute_facts,
)


def facts_with(*candidates: tuple[CorrectionType, int]) -> Facts:
    """Facts that list these types and amounts, and `insufficient_evidence`."""
    listed = [*candidates, ("insufficient_evidence", 0)]
    return Facts(
        case_id="case-1",
        differences={},
        day_counts={},
        candidates=tuple(
            Candidate(
                id=f"c-{n:012x}", type=kind, record_ids=(), amount_cents=cents, counterparty=None
            )
            for n, (kind, cents) in enumerate(listed)
        ),
        amount_at_stake_cents=0,
        clear_match=False,
        supported_no_action=frozenset(),
    )


def notes(*texts: str) -> tuple[Note, ...]:
    """Notes with these texts."""
    return tuple(Note(id=f"note-{n}", text=text) for n, text in enumerate(texts))


def type_of(facts: Facts, candidate_id: str) -> str:
    """The type of a chosen candidate."""
    return next(c.type for c in facts.candidates if c.id == candidate_id)


def test_rules_follow_the_documented_order() -> None:
    assert baselines.RULE_ORDER == ORDER
    for first, second in permutations(ORDER[:-1], 2):
        facts = facts_with((first, 0), (second, 0))
        expected = min(first, second, key=ORDER.index)
        assert type_of(facts, baselines.rules_only(facts)) == expected
    nothing = facts_with()
    assert type_of(nothing, baselines.rules_only(nothing)) == "insufficient_evidence"


def test_rules_take_the_largest_amount_then_the_smallest_id() -> None:
    larger = facts_with(("refund_too_high", 3_000), ("refund_too_high", 7_000))
    assert baselines.rules_only(larger) == larger.candidates[1].id
    equal = facts_with(("refund_too_high", 7_000), ("refund_too_high", 7_000))
    assert baselines.rules_only(equal) == equal.candidates[0].id


def test_rules_on_a_real_case() -> None:
    day = date(2026, 4, 1)
    case = RefundCase(
        id="case-1",
        as_of=date(2026, 5, 1),
        booking=Booking(id="b", cancelled_on=day),
        payment=Payment(id="p", amount_cents=20_000, paid_on=day),
        fare_rules=FareRules(id="f", cancellation_fee_cents=4_000),
        refunds=(Refund(id="r", amount_cents=16_000, refunded_on=day),),
        settlement=Settlement(
            id="s", expected_cents=16_000, settled_cents=16_000, settled_on=day, due_on=day
        ),
    )
    facts = compute_facts(case)
    assert type_of(facts, baselines.rules_only(facts)) == "fee_retained_correctly"


LESSONS: list[tuple[tuple[Note, ...], CorrectionType]] = [
    (notes("The airline cancelled."), "refund_too_low"),
    (notes("Airline cancelled late."), "refund_too_low"),
    (notes("The customer changed her mind."), "fee_retained_correctly"),
    (notes("Paid twice by mistake."), "duplicate_refund"),
]
BOTH = facts_with(("fee_retained_correctly", 0), ("refund_too_low", 4_000))


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("AIRLINE cancelled!", "refund_too_low"),
        ("customer changed plans", "fee_retained_correctly"),
        # Nothing known: the prior decides, two examples against one.
        ("zzz", "refund_too_low"),
        # The words point to a type that is not feasible here.
        ("paid twice by mistake", "refund_too_low"),
    ],
)
def test_bag_of_words_learns_from_the_words(text: str, expected: str) -> None:
    model = baselines.train_bag_of_words(LESSONS)
    assert type_of(BOTH, model.choose(notes(text), BOTH)) == expected


def test_bag_of_words_uses_pairs_of_words() -> None:
    # The same words on both sides; only their order differs.
    lessons: list[tuple[tuple[Note, ...], CorrectionType]] = [
        (notes("airline not customer"), "refund_too_low"),
        (notes("customer not airline"), "fee_retained_correctly"),
    ]
    model = baselines.train_bag_of_words(lessons)
    for text, expected in [(n[0].text, kind) for n, kind in lessons]:
        assert type_of(BOTH, model.choose(notes(text), BOTH)) == expected


def test_bag_of_words_has_no_pair_across_two_notes() -> None:
    lessons: list[tuple[tuple[Note, ...], CorrectionType]] = [
        (notes("red green", "blue"), "refund_too_low"),
        (notes("green blue", "red"), "fee_retained_correctly"),
    ]
    model = baselines.train_bag_of_words(lessons)
    reference = NaiveBayes(lessons)
    for texts in permutations(("red", "green", "blue")):
        asked = notes(" ".join(texts))
        assert model.choose(asked, BOTH) == reference.choose(asked, BOTH)
    assert type_of(BOTH, model.choose(notes("green blue"), BOTH)) == "fee_retained_correctly"


def test_bag_of_words_breaks_ties_by_name_and_falls_back() -> None:
    tie = baselines.train_bag_of_words(
        [(notes("same"), "refund_too_low"), (notes("same"), "fee_retained_correctly")]
    )
    assert type_of(BOTH, tie.choose(notes("same"), BOTH)) == "fee_retained_correctly"
    unknown = baselines.train_bag_of_words([(notes("same"), "duplicate_refund")])
    assert type_of(BOTH, unknown.choose(notes("same"), BOTH)) == "insufficient_evidence"


def test_both_baselines_match_the_definition_on_every_case(
    development: list[Item], test_set: list[Item]
) -> None:
    examples = [(item.case.notes, true_type(item)) for item in development]
    model = baselines.train_bag_of_words(examples)
    reference = NaiveBayes(examples)
    for item in [*development, *test_set]:
        assert baselines.rules_only(item.facts) == rules(item.facts), item.case.id
        chosen = model.choose(item.case.notes, item.facts)
        assert chosen == reference.choose(item.case.notes, item.facts), item.case.id


def true_type(item: Item) -> CorrectionType:
    """The true type, as a `CorrectionType`."""
    return next(c.type for c in item.facts.candidates if c.id == item.truth.candidate_id)


def test_each_baseline_is_right_in_at_most_half_of_the_test_set(
    development: list[Item], test_set: list[Item]
) -> None:
    model = NaiveBayes([(item.case.notes, item.truth.type) for item in development])
    expected = {
        "rules_only": sum(rules(i.facts) == i.truth.candidate_id for i in test_set),
        "bag_of_words": sum(
            model.choose(i.case.notes, i.facts) == i.truth.candidate_id for i in test_set
        ),
    }
    assert baselines.baseline_scores() == expected
    assert max(expected.values()) <= 25


def test_bag_of_words_is_a_fair_attempt(development: list[Item]) -> None:
    # On the notes it was trained on it must do clearly better than the rules without notes.
    model = NaiveBayes([(item.case.notes, item.truth.type) for item in development])
    learned = sum(model.choose(i.case.notes, i.facts) == i.truth.candidate_id for i in development)
    without_notes = sum(rules(i.facts) == i.truth.candidate_id for i in development)
    assert learned >= 60
    assert learned > without_notes


def test_baselines_need_only_the_standard_library_and_recon() -> None:
    tree = ast.parse(Path(baselines.__file__).read_text(encoding="utf-8"))
    imported = {
        name.split(".")[0]
        for node in ast.walk(tree)
        for name in (
            [alias.name for alias in node.names]
            if isinstance(node, ast.Import)
            else [node.module or ""]
            if isinstance(node, ast.ImportFrom)
            else []
        )
    }
    assert "recon" in imported
    assert imported - set(sys.stdlib_module_names) - {"recon"} == set()
