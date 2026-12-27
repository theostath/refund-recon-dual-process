"""What `reduce_case` leaves alone, and that it depends on its input only."""

from p1_support import SHOWN_ORDER, Script, ids_of, make_case, texts_of

from recon.facts import RefundCase, compute_facts
from recon.privacy import reduce_case

NOTES = ("Anton Sellerby, a@example.com, form R.", "anton rang Kirsten. PERSON_1 did not.", "")
REFERENCES = {i: f"Anton's {i}, for Kirsten {n}" for n, i in enumerate(SHOWN_ORDER)}


def _detector() -> Script:
    return Script("Anton Sellerby Kirsten")


def _without_texts(case: RefundCase) -> dict[str, object]:
    """Everything of a case but its free texts."""
    data = case.model_dump()
    for value in data.values():
        for record in value if isinstance(value, tuple | list) else [value]:
            if isinstance(record, dict):
                record.pop("text", None)
                record.pop("reference_text", None)
    return data


def test_only_the_texts_change() -> None:
    case = make_case(*NOTES, references=REFERENCES)
    reduced = reduce_case(case, _detector()).case
    assert isinstance(reduced, RefundCase)
    assert _without_texts(reduced) == _without_texts(case)
    assert ids_of(reduced) == ids_of(case)  # the order of the records too
    assert compute_facts(reduced) == compute_facts(case)
    before, after = texts_of(case), texts_of(reduced)
    assert all(before[i] != after[i] for i in before if before[i])


def test_the_given_case_is_not_changed() -> None:
    case = make_case(*NOTES, references=REFERENCES)
    before = case.model_dump_json()
    reduce_case(case, _detector())
    assert case.model_dump_json() == before
    assert case == make_case(*NOTES, references=REFERENCES)


def test_the_same_case_gives_the_same_result() -> None:
    case = make_case(*NOTES, references=REFERENCES)
    first = reduce_case(case, _detector())
    # Another case in between: no number or name may stay from one case to the next.
    reduce_case(make_case("Zoe Adams, z@example.com"), Script("Zoe Adams"))
    second = reduce_case(case, _detector())
    assert second == first
    assert list(second.names) == list(first.names)


def test_a_case_without_texts_stays_equal() -> None:
    case = make_case()
    result = reduce_case(case, _detector())
    assert result.case == case
    assert result.names == {}
