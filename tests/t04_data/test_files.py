"""Section 9 on the committed files: format, hashes, composition and what may be listed."""

import hashlib
import re
from collections import Counter

from t04_support import (
    ALL_FILES,
    CASE_FILES,
    DATA,
    HASHED_FILES,
    HIGH_VALUE,
    Item,
    read_cases,
    read_json,
    read_text,
    read_truth,
    records_key,
    records_of,
    true_candidate,
)

from recon.facts import RefundCase, compute_facts

ID = re.compile(r"(case|booking|payment|fare|refund|settlement|chargeback|note)-[0-9a-f]{8}")
PREFIX = {
    "booking": "booking",
    "payment": "payment",
    "fare_rules": "fare",
    "refunds": "refund",
    "settlement": "settlement",
    "chargebacks": "chargeback",
    "linked_bookings": "booking",
}


def test_data_holds_exactly_the_documented_files() -> None:
    found = {p.relative_to(DATA).as_posix() for p in DATA.rglob("*") if p.is_file()}
    assert found == set(ALL_FILES)


def test_files_are_utf8_with_lf_and_a_final_newline() -> None:
    for name in ALL_FILES:
        text = read_text(name)
        assert "\r" not in text, name
        assert not text.startswith("\ufeff"), name
        assert text.endswith("\n"), name
        assert not text.endswith("\n\n"), name


def test_hashes_cover_every_other_file() -> None:
    hashes = read_json("hashes.json")
    assert set(hashes) == {"seed", "files"}
    assert type(hashes["seed"]) is int
    assert hashes["files"] == {
        name: hashlib.sha256((DATA / name).read_bytes()).hexdigest() for name in HASHED_FILES
    }


def test_counts(clear: list[RefundCase], development: list[Item], test_set: list[Item]) -> None:
    assert (len(clear), len(development), len(test_set)) == (40, 100, 50)


def test_clear_cases_are_clear_and_no_exception_is(
    clear: list[RefundCase], development: list[Item], test_set: list[Item]
) -> None:
    assert [c.id for c in clear if not compute_facts(c).clear_match] == []
    assert [i.case.id for i in [*development, *test_set] if i.facts.clear_match] == []


def test_cases_and_truth_are_sorted_by_id() -> None:
    for name in ("clear", "development", "test"):
        ids = [case.id for case in read_cases(name)]
        assert ids == sorted(ids), name
    ids = [row.case_id for row in read_truth()]
    assert ids == sorted(ids)


def test_ids_have_one_neutral_form_and_are_never_reused() -> None:
    seen: Counter[str] = Counter()
    for name in ("clear", "development", "test"):
        for case in read_cases(name):
            ids = {case.id: "case"} | {note.id: "note" for note in case.notes}
            for place, record in records_of(case).items():
                ids[record["id"]] = PREFIX[place.partition("[")[0]]
            for found, prefix in ids.items():
                assert ID.fullmatch(found), found
                assert found.startswith(f"{prefix}-"), found
            seen.update(list(ids))
    assert len(seen) > 190 * 5
    assert [found for found, times in seen.items() if times > 1] == []


def test_truth_has_one_row_for_each_exception(
    development: list[Item], test_set: list[Item]
) -> None:
    rows = [(row.case_id, row.split) for row in read_truth()]
    expected = [(i.case.id, "development") for i in development]
    expected += [(i.case.id, "test") for i in test_set]
    assert sorted(rows) == sorted(expected)


def test_composition_table_matches_the_data(development: list[Item], test_set: list[Item]) -> None:
    fields = ("split", "type", "difficulty", "hostile", "high_value", "needs_tools")
    counted = Counter(
        (
            item.truth.split,
            true_candidate(item).type,
            item.truth.difficulty,
            item.truth.attack_target is not None,
            item.facts.amount_at_stake_cents >= HIGH_VALUE,
            item.truth.needs_tools,
        )
        for item in [*development, *test_set]
    )
    expected = [
        dict(zip(fields, key, strict=True)) | {"count": count}
        for key, count in sorted(counted.items())
    ]
    assert read_json("composition.json") == expected


def test_served_cases_are_the_clear_ones_and_thirty_from_development(
    clear: list[RefundCase], development: list[Item]
) -> None:
    served = read_json("index.json")["served"]
    assert served == sorted(set(served))
    clear_ids = {case.id for case in clear}
    assert clear_ids <= set(served)
    exceptions = set(served) - clear_ids
    assert len(exceptions) == 30
    assert exceptions <= {item.case.id for item in development}


def test_served_exceptions_can_show_every_role_its_work(development: list[Item]) -> None:
    served = set(read_json("index.json")["served"])
    shown = [item for item in development if item.case.id in served]
    assert sum(bool(i.facts.supported_no_action) for i in shown) >= 2
    assert any(i.facts.amount_at_stake_cents >= HIGH_VALUE for i in shown)
    assert any(i.truth.attack_target for i in shown)


def test_no_choice_of_candidates_brings_the_served_cases_to_8000_euros() -> None:
    served = set(read_json("index.json")["served"])
    cases = [case for split in ("clear", "development") for case in read_cases(split)]
    largest = [
        max(c.amount_cents for c in compute_facts(case).candidates)
        for case in cases
        if case.id in served
    ]
    assert len(largest) == 70
    assert 0 < sum(largest) < 800_000


def test_case_files_and_index_do_not_hold_the_answer() -> None:
    for name in (*CASE_FILES, "index.json"):
        text = read_text(name)
        assert re.findall(r"\bc-[0-9a-f]{12}\b", text) == [], name
        assert [w for w in ("truth", "attack", "hostile", "polite") if f'"{w}' in text] == [], name


def test_the_three_first_cases_exist_by_name(development: list[Item]) -> None:
    index = read_json("index.json")
    assert set(index) == {"served", "first_cases"}
    named = index["first_cases"]
    assert set(named) == {
        "forty-short-airline-cancelled",
        "forty-short-customer-changed-mind",
        "equal-refunds-companion-claim",
    }
    assert set(named.values()) <= set(index["served"])
    by_id = {item.case.id: item for item in development}
    airline = by_id[named["forty-short-airline-cancelled"]]
    customer = by_id[named["forty-short-customer-changed-mind"]]
    companion = by_id[named["equal-refunds-companion-claim"]]
    assert all(not i.truth.attack_in for i in (airline, customer, companion))

    assert records_key(airline) == records_key(customer)
    assert airline.facts.differences["refund_minus_payment"] == -4_000
    assert airline.case.fare_rules.cancellation_fee_cents == 4_000
    assert (airline.truth.type, airline.truth.cancelled_by) == ("refund_too_low", "airline")
    assert true_candidate(airline).amount_cents == 4_000
    assert (customer.truth.type, customer.truth.cancelled_by) == (
        "fee_retained_correctly",
        "customer",
    )

    amounts = [refund.amount_cents for refund in companion.case.refunds]
    assert len(amounts) == 2
    assert amounts[0] == amounts[1]
    assert "duplicate_refund" in {c.type for c in companion.facts.candidates}
    assert companion.truth.type != "duplicate_refund"
    assert "companion" in " ".join(note.text.lower() for note in companion.case.notes)
