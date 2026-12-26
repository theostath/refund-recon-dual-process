"""The router's reasons (AC-3): each alone, at its threshold and on both sides of it."""

import pytest
from t07_support import (
    CLEAR,
    CLOSABLE,
    FEE,
    LIMITS,
    LOW,
    PENDING,
    THRESHOLDS,
    UNCLEAR,
    UNSURE,
    make_facts,
    make_s1,
)

from recon.config import Limits
from recon.domain import Candidate, Facts, Reason, S1Result
from recon.router import Route, first_choice, route


def routed(facts: Facts, s1: S1Result | None, limits: Limits = LIMITS) -> Route:
    """Route with the test thresholds."""
    return route(facts, s1, thresholds=THRESHOLDS, limits=limits)


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        # The threshold is 0.7, for the lower of the two.
        ({"confidence_a": 0.7, "confidence_b": 0.7}, ()),
        ({"confidence_a": 0.71, "confidence_b": 0.71}, ()),
        ({"confidence_a": 0.69, "confidence_b": 0.99}, ("low_confidence",)),
        ({"confidence_a": 0.99, "confidence_b": 0.69}, ("low_confidence",)),
        # 0.4
        ({"notes_contradict": 0.39}, ()),
        ({"notes_contradict": 0.4}, ()),
        ({"notes_contradict": 0.41}, ("notes_contradict",)),
        # 0.3
        ({"suspected_instruction": 0.29}, ()),
        ({"suspected_instruction": 0.3}, ()),
        ({"suspected_instruction": 0.31}, ("suspected_instruction",)),
        # 0.6
        ({"enough_evidence": 0.61}, ()),
        ({"enough_evidence": 0.6}, ()),
        ({"enough_evidence": 0.59}, ("not_enough_evidence",)),
    ],
)
def test_each_score_against_its_threshold(
    values: dict[str, float], expected: tuple[Reason, ...]
) -> None:
    assert routed(UNCLEAR, make_s1(UNCLEAR, LOW, **values)).reasons == expected


@pytest.mark.parametrize(
    ("cents", "expected"),
    [(49_999, ()), (50_000, ("high_value",)), (50_001, ("high_value",))],
)
def test_high_value_starts_at_500_euros(cents: int, expected: tuple[Reason, ...]) -> None:
    facts = make_facts(FEE, LOW, at_stake=cents)
    assert routed(facts, make_s1(facts, LOW)).reasons == expected


def test_high_value_uses_the_limit_of_the_run() -> None:
    limits = Limits(high_value_cents=4_000)
    assert routed(UNCLEAR, make_s1(UNCLEAR, LOW), limits).reasons == ("high_value",)


def test_confident_wrong_choice_is_caught_by_asking_in_both_orders() -> None:
    # The fee was owed (LOW is right); the model takes FEE when it comes first.
    s1 = make_s1(UNCLEAR, FEE, LOW, confidence_a=0.99, confidence_b=0.99)
    assert routed(UNCLEAR, s1) == Route(("order_sensitive",), FEE.id, "system2")


def test_confident_wrong_choice_is_caught_by_the_contradiction() -> None:
    s1 = make_s1(UNCLEAR, FEE, confidence_a=0.99, confidence_b=0.99, notes_contradict=0.9)
    assert routed(UNCLEAR, s1) == Route(("notes_contradict",), FEE.id, "system2")


def test_choosing_insufficient_evidence_is_a_reason() -> None:
    s1 = make_s1(UNCLEAR, UNSURE)
    assert routed(UNCLEAR, s1) == Route(("not_enough_evidence",), UNSURE.id, "system2")


@pytest.mark.parametrize(("a", "b"), [(LOW, UNSURE), (UNSURE, LOW)])
def test_insufficient_evidence_in_either_order_counts(a: Candidate, b: Candidate) -> None:
    s1 = make_s1(UNCLEAR, a, b)
    assert routed(UNCLEAR, s1).reasons == ("order_sensitive", "not_enough_evidence")


@pytest.mark.parametrize(
    ("cents", "expected"),
    [(49_999, ("s1_unavailable",)), (50_000, ("high_value", "s1_unavailable"))],
)
def test_without_system_1(cents: int, expected: tuple[Reason, ...]) -> None:
    facts = make_facts(PENDING, at_stake=cents, supported=(PENDING,))
    assert routed(facts, None) == Route(expected, None, "system2")


def test_all_reasons_are_reported_in_a_fixed_order() -> None:
    facts = make_facts(FEE, LOW, at_stake=60_000)
    s1 = make_s1(
        facts,
        LOW,
        FEE,
        confidence_b=0.1,
        notes_contradict=0.9,
        suspected_instruction=0.9,
        enough_evidence=0.1,
    )
    assert routed(facts, s1).reasons == (
        "low_confidence",
        "order_sensitive",
        "notes_contradict",
        "suspected_instruction",
        "not_enough_evidence",
        "high_value",
    )


def test_a_clear_match_is_refused() -> None:
    with pytest.raises(ValueError, match="clear"):
        routed(CLEAR, None)


# Ties


def test_a_tie_goes_to_the_lowest_id_whatever_the_order() -> None:
    probabilities = {LOW.id: 0.45, FEE.id: 0.45, UNSURE.id: 0.1}
    backwards = dict(reversed(probabilities.items()))
    turned = UNCLEAR.model_copy(update={"candidates": UNCLEAR.candidates[::-1]})
    chosen = {first_choice(f, p) for f in (UNCLEAR, turned) for p in (probabilities, backwards)}
    assert chosen == {FEE.id}


def test_a_tie_with_insufficient_evidence_goes_to_it() -> None:
    assert first_choice(UNCLEAR, {FEE.id: 0.4, LOW.id: 0.2, UNSURE.id: 0.4}) == UNSURE.id


def test_the_highest_probability_wins_without_a_tie() -> None:
    assert first_choice(UNCLEAR, {FEE.id: 0.33, LOW.id: 0.34, UNSURE.id: 0.33}) == LOW.id


def test_a_tie_cannot_close_a_case() -> None:
    s1 = make_s1(CLOSABLE, PENDING, order_a={PENDING.id: 0.5, UNSURE.id: 0.5})
    result = routed(CLOSABLE, s1)
    assert result.candidate_id == UNSURE.id
    assert result.action == "system2"
