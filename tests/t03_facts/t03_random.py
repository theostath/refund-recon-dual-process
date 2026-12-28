"""Seeded random cases, as plain JSON data."""

import random
from datetime import date, timedelta

AS_OF = date(2026, 5, 10)


def day(rng: random.Random, earliest: int, latest: int) -> str:
    """ISO date between two offsets in days from `AS_OF`."""
    return (AS_OF + timedelta(days=rng.randint(earliest, latest))).isoformat()


def random_case(rng: random.Random, number: int) -> dict[str, object]:
    """One valid case. Amounts come from a few related values, so that exact matches are common."""
    names = iter(rng.sample(range(16**6), 20))

    def new_id() -> str:
        return f"rec-{next(names):06x}"

    payment = rng.choice([100, 15_000, 20_000, 50_000])
    fee = rng.choice([0, 0, 0, payment // 5, payment])
    after_fee = payment - fee
    amounts = rng.choice(
        [
            [],
            [payment],
            [payment],
            [after_fee],
            [payment, payment],
            [payment // 2, payment // 2],
            [after_fee, after_fee, after_fee],
            [payment - 1],
            [payment + 1],
            [payment, 7],
        ]
    )
    amounts = [cents for cents in amounts if cents > 0]
    expected = rng.choice([sum(amounts), sum(amounts), sum(amounts), after_fee])
    settled = rng.choice([expected, expected, 0, 0, expected // 2, expected + 1])
    charged_back = rng.choice([[], [], [], [payment], [payment // 4, payment // 4], [1]])
    owed = rng.choice([[], [], [], [payment], [after_fee, payment], [7]])
    return {
        "id": f"case-{number}",
        "as_of": AS_OF.isoformat(),
        "booking": {"id": new_id(), "cancelled_on": day(rng, -40, -30)},
        "payment": {"id": new_id(), "amount_cents": payment, "paid_on": day(rng, -90, -41)},
        "fare_rules": {"id": new_id(), "cancellation_fee_cents": fee},
        "refunds": [
            {"id": new_id(), "amount_cents": cents, "refunded_on": day(rng, -29, -26)}
            for cents in amounts
        ],
        "settlement": {
            "id": new_id(),
            "expected_cents": expected,
            "settled_cents": settled,
            "settled_on": day(rng, -20, 0) if settled else None,
            "due_on": day(rng, -3, 3),
        },
        "chargebacks": [
            {"id": new_id(), "amount_cents": cents, "opened_on": day(rng, -25, 0)}
            for cents in charged_back
        ],
        "linked_bookings": [{"id": new_id(), "refund_outstanding_cents": cents} for cents in owed],
        "notes": [{"id": new_id(), "text": "Customer called."}],
    }
