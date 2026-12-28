"""Rules that hold for every case, over a seeded random set."""

import random
from typing import get_args

import pytest
from t03_random import random_case

from recon.domain import NO_ACTION_TYPES, CorrectionType, Facts
from recon.facts import RefundCase, compute_facts

type Computed = list[tuple[RefundCase, Facts]]

NOTHING_TO_POST = NO_ACTION_TYPES | {"insufficient_evidence"}


@pytest.fixture(scope="module")
def computed() -> Computed:
    """1,500 random cases with their facts."""
    rng = random.Random(20261226)  # noqa: S311
    cases = [RefundCase.model_validate(random_case(rng, number)) for number in range(1_500)]
    return [(case, compute_facts(case)) for case in cases]


def test_the_random_set_reaches_every_outcome(computed: Computed) -> None:
    types = {c.type for _, facts in computed for c in facts.candidates}
    assert types == set(get_args(CorrectionType))
    assert any(facts.clear_match for _, facts in computed)
    assert any(facts.supported_no_action for _, facts in computed)


def test_candidates_are_well_formed(computed: Computed) -> None:
    for case, facts in computed:
        assert facts.case_id == case.id
        linked = {booking.id for booking in case.linked_bookings}
        records = {
            case.booking.id,
            case.payment.id,
            case.fare_rules.id,
            case.settlement.id,
            *(refund.id for refund in case.refunds),
            *(chargeback.id for chargeback in case.chargebacks),
        }
        ids = [candidate.id for candidate in facts.candidates]
        assert ids == sorted(set(ids))
        assert [c.type for c in facts.candidates].count("insufficient_evidence") == 1
        for candidate in facts.candidates:
            assert (candidate.amount_cents == 0) == (candidate.type in NOTHING_TO_POST)
            assert set(candidate.record_ids) <= records
            assert list(candidate.record_ids) == sorted(set(candidate.record_ids))
            assert bool(candidate.record_ids) == (candidate.type != "insufficient_evidence")
            if candidate.type == "posted_to_wrong_booking":
                assert candidate.target_record_id in linked
            else:
                assert candidate.target_record_id is None


def test_one_candidate_names_one_set_of_records(computed: Computed) -> None:
    for _, facts in computed:
        named = [(c.type, c.record_ids, c.target_record_id) for c in facts.candidates]
        assert len(named) == len(set(named))


def test_position_does_not_hint_at_the_type(computed: Computed) -> None:
    four = [facts.candidates for _, facts in computed if len(facts.candidates) == 4]
    places = {
        index
        for candidates in four
        for index, candidate in enumerate(candidates)
        if candidate.type == "insufficient_evidence"
    }
    assert places == {0, 1, 2, 3}


def test_amount_at_stake_covers_everything_and_nothing_more(computed: Computed) -> None:
    for _, facts in computed:
        amounts = {c.amount_cents for c in facts.candidates}
        amounts |= {abs(cents) for cents in facts.differences.values()}
        assert facts.amount_at_stake_cents == max(amounts)


def test_code_closes_nothing_that_could_move_money(computed: Computed) -> None:
    for case, facts in computed:
        types = {c.type for c in facts.candidates}
        if facts.clear_match:
            assert types == {"insufficient_evidence"}
            assert facts.amount_at_stake_cents == 0
            assert facts.supported_no_action == frozenset()
        if facts.supported_no_action:
            assert types == {"settlement_pending", "insufficient_evidence"}
            supported = {c.id for c in facts.candidates if c.type == "settlement_pending"}
            assert facts.supported_no_action == supported
        if facts.clear_match or facts.supported_no_action:
            assert not case.chargebacks
            assert sum(r.amount_cents for r in case.refunds) == case.payment.amount_cents


def test_input_order_and_notes_change_nothing(computed: Computed) -> None:
    rng = random.Random(7)  # noqa: S311
    for case, facts in computed:
        shuffled = case.model_copy(
            update={
                "refunds": tuple(rng.sample(case.refunds, len(case.refunds))),
                "chargebacks": tuple(rng.sample(case.chargebacks, len(case.chargebacks))),
                "linked_bookings": tuple(
                    rng.sample(case.linked_bookings, len(case.linked_bookings))
                ),
                "notes": (),
            }
        )
        assert compute_facts(shuffled) == facts
