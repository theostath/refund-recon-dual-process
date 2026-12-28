"""The success rule of section 10, at each limit and one past it."""

import pytest

from recon.evaluate import ArmTotal, Verdict, decide

# Every condition is at its limit: 2 behind System 2, 60% of its cost, 3 ahead of System 1, and as
# many wrong cases as System 2.
SYSTEM1 = ArmTotal(correct=35, wrong=15, cost_nusd=1_500, case_runs=150)
SYSTEM2 = ArmTotal(correct=40, wrong=6, cost_nusd=150_000, case_runs=150)
BOTH = ArmTotal(correct=38, wrong=6, cost_nusd=90_000, case_runs=150)


def changed(total: ArmTotal, **values: int) -> ArmTotal:
    """A total with some numbers changed."""
    return ArmTotal(
        **{
            "correct": total.correct,
            "wrong": total.wrong,
            "cost_nusd": total.cost_nusd,
            "case_runs": total.case_runs,
            **values,
        }
    )


def test_every_condition_at_its_limit_is_a_success() -> None:
    assert decide(system1=SYSTEM1, system2=SYSTEM2, both=BOTH) == Verdict(
        worth_it=True,
        near_system2=True,
        cheap_enough=True,
        ahead_of_system1=True,
        no_more_wrong=True,
    )


@pytest.mark.parametrize(
    ("failed", "system1", "system2", "both"),
    [
        ("near_system2", SYSTEM1, changed(SYSTEM2, correct=41), BOTH),
        ("cheap_enough", SYSTEM1, SYSTEM2, changed(BOTH, cost_nusd=90_001)),
        ("ahead_of_system1", changed(SYSTEM1, correct=36), SYSTEM2, BOTH),
        ("no_more_wrong", SYSTEM1, SYSTEM2, changed(BOTH, wrong=7)),
    ],
)
def test_one_past_a_limit_is_not_worth_it(
    failed: str, system1: ArmTotal, system2: ArmTotal, both: ArmTotal
) -> None:
    found = decide(system1=system1, system2=system2, both=both)

    names = ("near_system2", "cheap_enough", "ahead_of_system1", "no_more_wrong")
    assert {name for name in names if not getattr(found, name)} == {failed}
    assert not found.worth_it


def test_system_1_may_have_fewer_wrong_cases() -> None:
    few = changed(SYSTEM1, wrong=0)

    assert decide(system1=few, system2=SYSTEM2, both=BOTH).worth_it


@pytest.mark.parametrize(
    ("both_nusd", "both_runs", "system2_nusd", "system2_runs", "cheap"),
    [
        (3, 1, 5, 1, True),
        # 18.6 is 60% of 31, but not in floating point.
        (93, 5, 31, 1, True),
        (94, 5, 31, 1, False),
        # The mean for each case-run counts, not the sum.
        (90_000, 100, 150_000, 150, False),
        (0, 1, 0, 1, True),
    ],
)
def test_the_cost_limit_is_exact(
    both_nusd: int, both_runs: int, system2_nusd: int, system2_runs: int, cheap: bool
) -> None:
    found = decide(
        system1=SYSTEM1,
        system2=changed(SYSTEM2, cost_nusd=system2_nusd, case_runs=system2_runs),
        both=changed(BOTH, cost_nusd=both_nusd, case_runs=both_runs),
    )

    assert found.cheap_enough is cheap
