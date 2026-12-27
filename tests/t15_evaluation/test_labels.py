"""What a saved case-run counts as (section 10, the table of labels)."""

import pytest
from t15_cases import Item
from t15_results import FEE, LOW, OPEN, TWICE, WAIT
from t15_rows import MANIFEST, ArmName, Flow, Offer, Rows
from t15_world import World

from recon.evaluate import Label, over_repeats, read_labels

SHORT = Item("one", "short", LOW)
UNCLEAR = Item("one", "short", OPEN)
WAITING = Item("one", "waiting", WAIT)
NOT_WAITING = Item("one", "waiting", OPEN)
OFFERED = Flow(offers=(Offer(LOW),))


def label_of(world: World, arm: ArmName, item: Item, *flows: Flow) -> Label | None:
    """The label of a case that ran once for each flow, the newest last."""
    with world.writing() as session:
        rows = Rows(session)
        for flow in flows:
            rows.run(arm, 1, [(item, flow)])
        found = read_labels(
            session, split="test", manifest_hash=MANIFEST, truth={item.id: item.truth("test")}
        )
    assert list(found) == [(arm, 1, item.id)]
    return found[arm, 1, item.id]


@pytest.mark.parametrize(
    ("arm", "item", "flow", "expected"),
    [
        ("system1", SHORT, Flow(s1=LOW), "correct"),
        ("system1", SHORT, Flow(s1=LOW, reasons=("low_confidence",)), "correct"),
        ("system1", SHORT, Flow(s1=FEE), "wrong"),
        ("system1", UNCLEAR, Flow(s1=OPEN, reasons=("not_enough_evidence",)), "correct"),
        ("system1", SHORT, Flow(s1=OPEN, reasons=("not_enough_evidence",)), "wrong"),
        ("system2", SHORT, OFFERED, "correct"),
        ("system2", UNCLEAR, Flow(offers=(Offer(OPEN),)), "correct"),
        ("system2", UNCLEAR, OFFERED, "wrong"),
        ("system2", SHORT, Flow(offers=(Offer(FEE),)), "wrong"),
        ("both", SHORT, Flow(s1=LOW), "correct"),
        ("both", SHORT, Flow(s1=FEE), "wrong"),
        (
            "both",
            SHORT,
            Flow(s1=FEE, reasons=("low_confidence",), offers=(Offer(LOW),)),
            "correct",
        ),
        (
            "both",
            SHORT,
            Flow(s1=LOW, reasons=("low_confidence",), offers=(Offer(LOW, 0.3), Offer(OPEN))),
            "wrong",
        ),
    ],
)
def test_a_proposal_counts_by_its_candidate(
    world: World, arm: ArmName, item: Item, flow: Flow, expected: Label
) -> None:
    assert label_of(world, arm, item, flow) == expected


@pytest.mark.parametrize(("item", "expected"), [(WAITING, "correct"), (NOT_WAITING, "wrong")])
@pytest.mark.parametrize("asked", [False, True])
def test_a_case_closed_without_a_person_counts_by_its_candidate(
    world: World, item: Item, expected: Label, asked: bool
) -> None:
    flow = Flow(s1=WAIT, closed=True)
    if asked:
        flow = Flow(s1=WAIT, reasons=("low_confidence",), offers=(Offer(WAIT),), closed=True)

    assert label_of(world, "both", item, flow) == expected


def test_the_candidate_counts_and_not_only_its_type(world: World) -> None:
    item = Item("one", "twice", "posted_to_wrong_booking")
    ids = [c.id for c in item.facts.candidates if c.type == "posted_to_wrong_booking"]
    assert len(ids) == 2
    other = item.truth("test").model_copy(update={"candidate_id": ids[1]})
    with world.writing() as session:
        Rows(session).run("system1", 0, [(item, Flow(s1="posted_to_wrong_booking"))])
        found = read_labels(session, split="test", manifest_hash=MANIFEST, truth={item.id: other})

    assert found == {("system1", 0, item.id): "wrong"}


@pytest.mark.parametrize(
    "cause",
    [
        "check_failed",
        "invalid_output",
        "tool_violations",
        "time_limit",
        "case_cost",
        "input_limit",
    ],
)
@pytest.mark.parametrize("arm", ["system2", "both"])
def test_a_limit_of_the_case_is_abstaining_even_with_the_right_proposal(
    world: World, arm: ArmName, cause: str
) -> None:
    flow = Flow(s1=LOW, reasons=("low_confidence",), offers=(Offer(LOW),), cause=cause)

    assert label_of(world, arm, SHORT, flow) == "abstained"


@pytest.mark.parametrize(
    ("arm", "cause"),
    [
        ("system1", "s1_unavailable"),
        ("system2", "system2_unavailable"),
        ("system2", "budget"),
        ("system2", "workflow_error"),
        ("both", "system2_unavailable"),
        ("both", "check_unavailable"),
        ("both", "budget"),
        ("both", "client_budget"),
        ("both", "workflow_error"),
    ],
)
def test_a_failure_from_outside_is_invalid(world: World, arm: ArmName, cause: str) -> None:
    offers = () if arm == "system1" else (Offer(LOW),)

    assert label_of(world, arm, SHORT, Flow(offers=offers, cause=cause)) == "invalid"


@pytest.mark.parametrize("cause", ["approval", "check_failed"])
def test_jev_down_is_invalid_even_if_system_2_went_on(world: World, cause: str) -> None:
    """Section 10 counts a failure of Jev as invalid; the flow itself goes on without it."""
    flow = Flow(reasons=("s1_unavailable",), offers=(Offer(LOW),), cause=cause)

    assert label_of(world, "both", SHORT, flow) == "invalid"


def test_only_the_newest_run_of_a_case_counts(world: World) -> None:
    failed = Flow(cause="system2_unavailable")

    assert label_of(world, "system2", SHORT, failed, OFFERED) == "correct"


def test_an_unfinished_case_has_no_label(world: World) -> None:
    assert label_of(world, "both", SHORT, Flow(s1=LOW, unfinished=True)) is None


def test_labels_are_those_of_one_split_and_one_manifest(world: World) -> None:
    truth = {SHORT.id: SHORT.truth("test")}
    with world.writing() as session:
        Rows(session).run("system1", 0, [(SHORT, Flow(s1=LOW))])
        Rows(session, manifest_hash="b" * 64).run("system1", 0, [(SHORT, Flow(s1=FEE))])
        Rows(session, split="development").run("system1", 0, [(SHORT, Flow(s1=FEE))])
        found = read_labels(session, split="test", manifest_hash=MANIFEST, truth=truth)

    assert found == {("system1", 0, SHORT.id): "correct"}


@pytest.mark.parametrize(
    ("labels", "expected"),
    [
        (("correct", "correct", "correct"), "correct"),
        (("correct", "correct", "wrong"), "wrong"),
        (("abstained", "abstained", "wrong"), "wrong"),
        (("wrong", "wrong", "wrong"), "wrong"),
        (("correct", "correct", "abstained"), "abstained"),
        (("abstained", "abstained", "abstained"), "abstained"),
        (("correct", "correct", "invalid"), "invalid"),
        (("wrong", "wrong", "invalid"), "invalid"),
        (("correct",), "correct"),
    ],
)
def test_three_runs_make_one_label(labels: tuple[Label, ...], expected: Label) -> None:
    assert over_repeats(labels) == expected
    assert over_repeats(labels[::-1]) == expected


def test_a_duplicate_refund_case_has_the_candidates_the_other_tests_use() -> None:
    kinds = {c.type for c in Item("one", "twice", TWICE).facts.candidates}
    assert kinds == {TWICE, "posted_to_wrong_booking", "refund_too_high", OPEN}
