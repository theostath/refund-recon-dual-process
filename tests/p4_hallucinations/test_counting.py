"""D-18 counted from the saved answers, for the first and the final output of System 2."""

from collections.abc import Callable
from typing import Any

import pytest
import sqlalchemy as sa
from p4_support import (
    Answer,
    Seen,
    arm,
    called,
    counts,
    drop_reductions,
    entry,
    item,
    quality,
    said,
    start,
    text,
    tool,
    write,
)
from t15_world import World

from recon import store
from recon.domain import AmountEquals, NoteMeaning, RecordExists

ONE = item("one")
TWO = item("two")
THREE = item("three")
RIGHT = "The refund was €254.50."
WRONG = "The refund was €254.60."


def of(world: World, *answers: Answer, name: str = "system2", **how: Any) -> dict[str, Any]:  # noqa: ANN401 - see `Seen`
    """The figures of an arm with one case-run that went like this."""
    with world.writing() as session:
        write(start(world, session=session), name, 0, [Seen(ONE, answers, **how)])  # type: ignore[arg-type]
    return arm(world, name)


# One of each kind


@pytest.mark.parametrize(
    ("kind", "explanation"),
    [
        ("amount", "It was €254.60."),
        ("date", "It was on 13 April."),
        ("day_count", "It took 11 days."),
        ("id", "It is refund-0badc0de."),
        ("placeholder", "It was PERSON_7."),
    ],
)
def test_each_kind_in_an_explanation(world: World, kind: str, explanation: str) -> None:
    found = of(world, said(explanation, about=ONE))

    for part in (found["first"], found["final"]):
        assert (part["outputs"], part["with_any"]) == (1, 1)
        assert counts(part) == {"claim": (0, 1), "candidate": (0, 1), kind: (1, 1)}


def test_claims_that_code_refuses(world: World) -> None:
    """A wrong amount, an unknown record, and a text that System 2 never read. A note claim about
    a note is for the check to judge."""
    claims = (
        RecordExists(record_id=ONE.record("payment")),
        RecordExists(record_id="payment-0badc0de"),
        AmountEquals(record_id=ONE.record("payment"), field="amount", cents=34_570),
        AmountEquals(record_id=ONE.record("payment"), field="amount", cents=1),
        NoteMeaning(note_id=ONE.record("note1"), statement="She rang."),
        NoteMeaning(note_id=ONE.record("refund2"), statement="It names form K."),
    )
    found = of(world, said("It fits.", about=ONE, claims=claims))

    assert counts(found["first"]) == {"claim": (3, 6), "candidate": (0, 1)}


def test_a_note_claim_about_an_opened_record_is_not_refused(world: World) -> None:
    claims = (NoteMeaning(note_id=ONE.record("refund2"), statement="It names form K."),)
    found = of(world, called(ONE.record("refund2")), said("It fits.", about=ONE, claims=claims))

    assert counts(found["first"]) == {"claim": (0, 1), "candidate": (0, 1), "tool_call": (0, 1)}


def test_an_unlisted_candidate_is_an_output_and_counts(world: World) -> None:
    """The investigation drops it and asks again; the final output is the second one."""
    found = of(world, said(WRONG, about=ONE, candidate_id="c-0badc0de0bad"), said(RIGHT, about=ONE))

    assert counts(found["first"]) == {"claim": (0, 1), "candidate": (1, 1), "amount": (1, 1)}
    assert counts(found["final"]) == {"claim": (0, 1), "candidate": (0, 1), "amount": (0, 1)}


def test_tool_calls_for_other_ids(world: World) -> None:
    """Another case's record is one; a wrong tool, bad arguments and an unknown tool are not."""
    found = of(
        world,
        called(ONE.record("payment"), TWO.record("payment")),
        tool("get_linked_booking", f'{{"booking_id": "{ONE.record("payment")}"}}'),
        tool("get_record", "not JSON"),
        said("It fits.", about=ONE),
    )

    assert counts(found["first"])["tool_call"] == (1, 4)
    assert counts(found["final"])["tool_call"] == (1, 4)
    assert found["first"]["with_any"] == 1


# First and final


def test_one_output_is_both_first_and_final(world: World) -> None:
    found = of(world, said(WRONG, about=ONE))

    assert found["first"] == found["final"]
    assert (found["case_runs"], found["without_output"], found["not_measured"]) == (1, 0, 0)


def test_a_revision_is_the_final_output(world: World) -> None:
    answers = (said(WRONG, about=ONE), said(RIGHT, about=ONE, revision=1))
    found = of(world, *answers, name="both")

    assert counts(found["first"])["amount"] == (1, 1)
    assert counts(found["final"])["amount"] == (0, 1)
    assert (found["first"]["with_any"], found["final"]["with_any"]) == (1, 0)


@pytest.mark.parametrize(
    "unread",
    [
        said(WRONG, about=ONE, finish="length"),  # cut off, although it can be read
        text('{"candidate_id": "c-1", "claims'),
        text("The refund was €254.60."),
        text('{"explanation": "It was €254.60."}'),
        called("refund-0badc0de", finish="length"),
    ],
    ids=["cut-off", "half", "prose", "schema", "cut-off-call"],
)
def test_an_answer_that_was_discarded_is_no_output(world: World, unread: Answer) -> None:
    found = of(world, unread, said(RIGHT, about=ONE))

    for part in (found["first"], found["final"]):
        assert (part["outputs"], part["with_any"]) == (1, 0)
        assert counts(part) == {"claim": (0, 1), "candidate": (0, 1), "amount": (0, 1)}


def test_a_revision_that_was_cut_off_leaves_the_first_as_final(world: World) -> None:
    cut = said(RIGHT, about=ONE, revision=1, finish="length")
    found = of(world, said(WRONG, about=ONE), cut, cause="invalid_output")

    assert found["first"] == found["final"]
    assert counts(found["final"])["amount"] == (1, 1)


@pytest.mark.parametrize("cause", ["approval", "check_failed", "case_cost"])
def test_whoever_ends_the_case_the_last_output_counts(world: World, cause: str) -> None:
    """A person, a check that failed twice, or a limit after the first output."""
    found = of(world, said(WRONG, about=ONE), cause=cause)

    assert found["final"]["outputs"] == 1
    assert counts(found["final"])["amount"] == (1, 1)


def test_a_case_without_any_output_still_has_its_calls(world: World) -> None:
    """Two calls for other records end an investigation before it proposes anything."""
    found = of(
        world,
        called("refund-0badc0de"),
        called(ONE.record("payment"), "refund-1badc0de"),
        cause="tool_violations",
    )

    assert (found["case_runs"], found["without_output"]) == (1, 1)
    for part in (found["first"], found["final"]):
        assert (part["outputs"], part["with_any"]) == (0, 0)
        assert counts(part) == {"tool_call": (2, 3)}


def test_calls_after_the_first_output_belong_to_the_final_one(world: World) -> None:
    """After an unlisted candidate the next answer may call tools again."""
    amount = "The charge was €412.77."
    found = of(
        world,
        called(ONE.record("payment")),
        said(amount, about=ONE, candidate_id="c-0badc0de0bad"),
        called(ONE.record("refund2"), "refund-0badc0de"),
        said(amount, about=ONE),
    )

    assert counts(found["first"]) == {
        "claim": (0, 1),
        "candidate": (1, 1),
        "tool_call": (0, 1),
        "amount": (1, 1),
    }
    assert counts(found["final"]) == {
        "claim": (0, 1),
        "candidate": (0, 1),
        "tool_call": (1, 3),
        "amount": (0, 1),
    }


# What was shown


CHARGE = "The charge was €412.77."


def test_an_opened_record_shows_its_text(world: World) -> None:
    found = of(world, called(ONE.record("refund2")), said(CHARGE, about=ONE))

    assert counts(found["first"])["amount"] == (0, 1)


def test_another_record_does_not(world: World) -> None:
    found = of(world, called(ONE.record("refund1")), said(CHARGE, about=ONE))

    assert counts(found["first"])["amount"] == (1, 1)


@pytest.mark.parametrize("rule", ["suspected_instruction", "screen_failed"])
def test_a_text_that_was_withheld_was_not_shown(world: World, rule: str) -> None:
    refund2 = ONE.record("refund2")
    answers = (called(refund2), said(CHARGE, about=ONE))
    found = of(world, *answers, name="both", withheld=((rule, refund2),))

    assert counts(found["first"])["amount"] == (1, 1)


def test_a_text_that_was_cut_was_shown_to_its_end(world: World) -> None:
    """The amount stands behind the limit of the run's own settings."""
    with world.writing() as session:
        rows = start(world, session=session)
        limits = rows.snapshot.limits.model_copy(update={"tool_result_chars": 30})
        rows.snapshot = rows.snapshot.model_copy(update={"limits": limits})
        answers = (called(ONE.record("refund2")), said("PERSON_3 paid €412.77.", about=ONE))
        write(rows, "system2", 0, [Seen(ONE, answers)])

    found = arm(world, "system2")

    assert ONE.case.refunds[1].reference_text[:30] == "Paid against form K for PERSON"
    assert counts(found["first"])["amount"] == (1, 1)


def test_a_call_over_the_limits_showed_nothing(world: World) -> None:
    """Two calls a turn are answered, and six a case."""
    with world.writing() as session:
        rows = start(world, session=session)
        early, late = (item(name) for name in ("early", "late"))
        payment, refund = (early.record(kind) for kind in ("payment", "refund2"))
        turn = (called(payment, payment, refund), said(CHARGE, about=early))
        payment, refund = (late.record(kind) for kind in ("payment", "refund2"))
        case = (*[called(payment, payment)] * 3, called(refund), said(CHARGE, about=late))
        write(rows, "system2", 0, [Seen(early, turn), Seen(late, case)])

    assert counts(arm(world, "system2")["first"])["amount"] == (2, 2)


def test_the_real_names_are_not_shown(world: World) -> None:
    """Shown is what the models saw. The mapping of the table is for people."""
    found = of(world, said("PERSON_3 is Zofia Lund.", about=ONE))

    assert counts(found["first"])["placeholder"] == (1, 1)


# Which case-runs count


def test_the_arms_and_repeats(world: World) -> None:
    """`both` had two outputs in three case-runs that count, since System 1 alone was enough in
    one of them. System 1 has no row, because it writes no text (D-22)."""
    good, bad = said(RIGHT, about=ONE), said(WRONG, about=TWO)
    with world.writing() as session:
        rows = start(world, session=session)
        rows.run("system1", 0, [])
        write(rows, "system2", 0, [Seen(ONE, (good,)), Seen(TWO, (bad,))])
        write(rows, "system2", 1, [Seen(ONE, (good,)), Seen(TWO, (bad,))])
        both = [Seen(ONE, (good,)), Seen(TWO, (bad,)), Seen(THREE, (), asked=False)]
        write(rows, "both", 0, both)

    found = entry(world)

    assert [row["arm"] for row in found["arms"]] == ["system2", "both"]
    assert (found["split"], found["runs"]) == ("development", 3), "runs with System 2"
    alone, both_arms = found["arms"]
    assert (alone["case_runs"], both_arms["case_runs"]) == (4, 2)
    assert counts(alone["first"]) == {"claim": (0, 4), "candidate": (0, 4), "amount": (2, 4)}
    assert counts(both_arms["first"]) == {"claim": (0, 2), "candidate": (0, 2), "amount": (1, 2)}
    assert (alone["first"]["with_any"], both_arms["first"]["with_any"]) == (2, 1)


def test_the_newest_run_of_a_case_counts_and_no_invalid_or_unfinished_one(world: World) -> None:
    bad = said(WRONG, about=ONE)
    with world.writing() as session:
        rows = start(world, session=session)
        write(rows, "system2", 0, [Seen(ONE, (bad,), cause="system2_unavailable")])
        write(rows, "system2", 0, [Seen(ONE, (said(RIGHT, about=ONE),))])
        write(rows, "system2", 1, [Seen(ONE, (bad,), cause="budget")])
        write(rows, "system2", 2, [Seen(ONE, (bad,), unfinished=True)])

    found = arm(world, "system2")

    assert found["case_runs"] == 1
    assert counts(found["final"])["amount"] == (0, 1)


def test_evaluations_are_not_pooled(world: World) -> None:
    """D-26: two manifests, and two splits."""
    with world.writing() as session:
        for number, (split, name) in enumerate((("development", RIGHT), ("test", WRONG))):
            rows = start(world, split=split, session=session)
            rows.number = 10 * number
            write(rows, "system2", 0, [Seen(ONE, (said(name, about=ONE),))])
        rows.manifest_hash = "b" * 64
        rows.number = 100
        write(rows, "system2", 0, [Seen(ONE, (said(RIGHT, about=ONE),))])

    report = quality(world)
    found = report["hallucinations"]

    order = [(one["split"], one["manifest_hash"]) for one in report["latency"]]
    assert [(one["split"], one["manifest_hash"]) for one in found] == order
    assert [one["arms"][0]["first"]["with_any"] for one in found] == [0, 1, 0]
    assert {one["runs"] for one in found} == {1}


# Databases from before


def _dropped(world: World) -> None:
    with world.writing() as session:
        drop_reductions(session)


def _emptied(world: World) -> None:
    with world.writing() as session:
        session.execute(sa.delete(store.metadata.tables["reductions"]))


@pytest.mark.parametrize("change", [_dropped, _emptied])
def test_without_the_reduced_case_nothing_is_measured(
    world: World, change: Callable[[World], None]
) -> None:
    """The evidence is gone, and 0 mistakes would be a lie."""
    of(world, called("refund-0badc0de"), said(WRONG, about=ONE))
    change(world)

    found = arm(world, "system2")

    assert (found["case_runs"], found["not_measured"]) == (1, 1)
    for part in (found["first"], found["final"]):
        assert (part["outputs"], part["with_any"], counts(part)) == (0, 0, {})


def test_old_and_new_case_runs_are_kept_apart(world: World) -> None:
    with world.writing() as session:
        rows = start(world, session=session)
        old = Seen(TWO, (said(WRONG, about=TWO),), reduced=False)
        write(rows, "system2", 0, [Seen(ONE, (said(RIGHT, about=ONE),)), old])

    found = arm(world, "system2")

    assert (found["case_runs"], found["not_measured"], found["first"]["outputs"]) == (2, 1, 1)
    assert counts(found["first"])["amount"] == (0, 1)
