"""Percentiles by nearest rank and their upper bounds, worked out by hand (D-13, D-15)."""

from fractions import Fraction
from math import comb
from typing import Any

import pytest
from p3_support import exactly, or_more


def figures(answered_ms: list[int], **options: int) -> dict[str, Any]:
    from recon.evaluation_quality import figures as real

    return real(answered_ms, **options)


# For n calls, which one from the fastest. The rank of a percentile is n * p / 100, rounded up:
#
#   n     p50           p95                p99
#   20    10            19                 (19.8 -> 20, but under 100 calls)
#   58    29            55.1   -> 56
#   59    29.5 -> 30    56.05  -> 57
#   99    49.5 -> 50    94.05  -> 95       (98.01 -> 99, but under 100 calls)
#   100   50            95                 99
#   298   149           283.1  -> 284      295.02 -> 296
#   299   149.5 -> 150  284.05 -> 285      296.01 -> 297
#
# The upper bounds are in `BOUNDS`.
RANKS: dict[int, dict[str, int | None]] = {
    1: {"p50": 1, "p95": None, "p99": None, "p95_upper": None, "p99_upper": None},
    19: {"p50": 10, "p95": None, "p99": None, "p95_upper": None, "p99_upper": None},
    20: {"p50": 10, "p95": 19, "p99": None, "p95_upper": None, "p99_upper": None},
    58: {"p50": 29, "p95": 56, "p99": None, "p95_upper": None, "p99_upper": None},
    59: {"p50": 30, "p95": 57, "p99": None, "p95_upper": 59, "p99_upper": None},
    93: {"p50": 47, "p95": 89, "p99": None, "p95_upper": 92, "p99_upper": None},
    99: {"p50": 50, "p95": 95, "p99": None, "p95_upper": 98, "p99_upper": None},
    100: {"p50": 50, "p95": 95, "p99": 99, "p95_upper": 99, "p99_upper": None},
    298: {"p50": 149, "p95": 284, "p99": 296, "p95_upper": 290, "p99_upper": None},
    299: {"p50": 150, "p95": 285, "p99": 297, "p95_upper": 291, "p99_upper": 299},
}


@pytest.mark.parametrize("n", RANKS)
def test_the_ranks_worked_out_by_hand(n: int) -> None:
    """Call number r took 10 * r ms, and they come in no order."""
    times = [10 * rank for rank in range(1, n + 1)]
    mixed = times[1::2][::-1] + times[::2]

    found = figures(mixed)

    expected = {name: rank and exactly(10 * rank) for name, rank in RANKS[n].items()}
    assert found == expected | {"slowest": exactly(10 * n)}


# The k-th fastest of n calls is at least the true p-th percentile if at most k - 1 calls are under
# it. Each call is under it with probability p, on its own. So the chance is that of at most k - 1
# successes in n throws. The bound is the least k whose chance is 95% or more.
#
#   p95, n = 58: even the slowest only has 1 - 0.95^58 = 94.9%, so there is no bound
#        n = 59: the slowest has 1 - 0.95^59 = 95.2%
#        n = 93: the second slowest has 1 - 0.95^93 - 93 * 0.05 * 0.95^92 = 95.002%
#   p99, n = 298: 1 - 0.99^298 = 94.996%;  n = 299: 1 - 0.99^299 = 95.05%
BOUNDS = [
    (95, 58, None),
    (95, 59, 59),
    (95, 93, 92),
    (95, 99, 98),
    (95, 100, 99),
    (95, 298, 290),
    (95, 299, 291),
    (99, 298, None),
    (99, 299, 299),
]


def chance(n: int, percent: int, k: int) -> Fraction:
    """That the k-th fastest of n is at least the percentile, without rounding."""
    p = Fraction(percent, 100)
    return sum(
        (comb(n, under) * p**under * (1 - p) ** (n - under) for under in range(k)), Fraction(0)
    )


@pytest.mark.parametrize(("percent", "n", "k"), BOUNDS)
def test_the_upper_bounds_follow_from_the_binomial_distribution(
    percent: int, n: int, k: int | None
) -> None:
    enough = Fraction(95, 100)
    if k is None:
        assert chance(n, percent, n) < enough
    else:
        assert chance(n, percent, k) >= enough > chance(n, percent, k - 1)
    if n in RANKS:
        assert RANKS[n][f"p{percent}_upper"] == k

    found = figures(list(range(1, n + 1)))

    assert found[f"p{percent}_upper"] == (k and exactly(k))


def test_equal_times_share_their_ranks() -> None:
    found = figures([200] * 10 + [100] * 10)
    assert (found["p50"], found["p95"], found["slowest"]) == (
        exactly(100),  # number 10
        exactly(200),
        exactly(200),
    )
    found = figures([7] * 99 + [9])
    assert (found["p95"], found["p99"], found["slowest"]) == (exactly(7), exactly(7), exactly(9))


def test_without_calls_there_is_no_figure() -> None:
    assert figures([]) == dict.fromkeys(("p50", "p95", "p95_upper", "p99", "p99_upper", "slowest"))


def test_a_timeout_is_a_call_that_took_the_limit_or_more() -> None:
    """20 calls are enough for p95 only with the timeout. It is number 20, and p95 is number 19."""
    found = figures([10 * n for n in range(1, 20)], timeouts=1)

    assert found["p50"] == exactly(100)
    assert found["p95"] == exactly(190)
    assert found["slowest"] == or_more()


def test_a_percentile_can_fall_among_the_timeouts() -> None:
    """Two of 20: number 19 is one of them. One of 59: the upper bound is number 59."""
    found = figures([10] * 18, timeouts=2)
    assert (found["p50"], found["p95"], found["slowest"]) == (exactly(10), or_more(), or_more())

    found = figures([10] * 58, timeouts=1)
    assert (found["p95"], found["p95_upper"]) == (exactly(10), or_more())

    found = figures([10] * 98, timeouts=2)
    assert (found["p95"], found["p99"]) == (exactly(10), or_more())


def test_only_timeouts() -> None:
    found = figures([], timeouts=1, limit_ms=10_000)
    assert (found["p50"], found["slowest"]) == (or_more(10_000), or_more(10_000))
    assert found["p95"] is None


def test_an_answer_just_under_the_limit_is_no_timeout() -> None:
    """59,999.6 ms is saved as 60,000, and a timeout is still slower."""
    found = figures([60_000], timeouts=1)
    assert (found["p50"], found["slowest"]) == (exactly(60_000), or_more())
