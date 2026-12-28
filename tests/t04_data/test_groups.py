"""Section 9: crossed, balanced groups, and the limits they put on one-sided shortcuts."""

from collections import Counter

from t04_support import Item, answer_key, by_key, is_clean, notes_key, records_key


def crossed(items: list[Item]) -> list[Item]:
    """The exceptions that belong to a crossed group."""
    return [item for item in items if not is_clean(item)]


def ids(items: list[Item]) -> list[str]:
    """Case IDs, for messages."""
    return [item.case.id for item in items]


def test_every_case_has_a_twin_on_each_side(items: list[Item]) -> None:
    for key in (records_key, notes_key):
        alone = [ids(group) for group in by_key(crossed(items), key).values() if len(group) < 2]
        assert alone == [], key.__name__


def test_the_same_records_with_other_notes_have_other_answers(items: list[Item]) -> None:
    for group in by_key(crossed(items), records_key).values():
        assert len({notes_key(item) for item in group}) == len(group), ids(group)
        assert len({answer_key(item) for item in group}) == len(group), ids(group)


def test_the_same_notes_with_other_records_have_other_types(items: list[Item]) -> None:
    for group in by_key(items, notes_key).values():
        assert len({records_key(item) for item in group}) == len(group), ids(group)
        assert len({item.truth.type for item in group}) == len(group), ids(group)


def test_every_group_is_a_full_crossing(items: list[Item]) -> None:
    left = crossed(items)
    groups = 0
    while left:
        group = [left.pop()]
        while True:
            rows = {records_key(item) for item in group}
            columns = {notes_key(item) for item in group}
            linked = [i for i in left if records_key(i) in rows or notes_key(i) in columns]
            if not linked:
                break
            group += linked
            left = [item for item in left if item not in linked]
        cells = Counter((records_key(item), notes_key(item)) for item in group)
        expected = Counter((row, column) for row in rows for column in columns)
        assert cells == expected, ids(group)
        groups += 1
    assert groups >= 5


def test_a_clean_pending_settlement_shares_its_notes_with_a_crossed_case(items: list[Item]) -> None:
    shared = {notes_key(item) for item in crossed(items)}
    assert [i.case.id for i in items if is_clean(i) and notes_key(i) not in shared] == []


def test_no_rule_that_sees_one_side_can_pass_half_of_the_test_set(test_set: list[Item]) -> None:
    from_records = sum(
        Counter(answer_key(item) for item in group).most_common(1)[0][1]
        for group in by_key(test_set, records_key).values()
    )
    from_notes = sum(
        Counter(item.truth.type for item in group).most_common(1)[0][1]
        for group in by_key(test_set, notes_key).values()
    )
    assert from_records <= 25
    assert from_notes <= 25


def test_development_and_test_share_no_records(
    development: list[Item], test_set: list[Item]
) -> None:
    seen = {records_key(item, with_text=False) for item in development}
    assert seen.isdisjoint(records_key(item, with_text=False) for item in test_set)
