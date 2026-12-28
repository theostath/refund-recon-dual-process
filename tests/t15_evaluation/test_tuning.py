"""Choosing thresholds from development data (section 10, "Tuning")."""

import ast
import re
from collections.abc import Sequence
from pathlib import Path

import pytest
from t15_cases import Item, write_folder
from t15_results import FEE, LOW, OPEN
from t15_rows import Flow, Offer, Rows
from t15_world import World, assert_private

from recon import evaluate
from recon.config import Limits, Thresholds
from recon.domain import CorrectionType, S1Result
from recon.evaluate import GRID, Judged, truth_of, tune_check, tune_router

ITEM = Item("one", "short", LOW)
IDS = [c.id for c in ITEM.facts.candidates]


def judged(
    *,
    right: bool = True,
    confidence: float = 1.0,
    contradict: float = 0.0,
    instruction: float = 0.0,
    enough: float = 1.0,
    other: CorrectionType | None = None,
) -> Judged:
    """System 1's view of a case; without a word, nothing in it raises a reason."""

    def order(kind: CorrectionType) -> dict[str, float]:
        return {i: 0.9 if i == ITEM.candidate(kind) else 0.05 for i in IDS}

    chosen: CorrectionType = LOW if right else FEE
    return Judged(
        facts=ITEM.facts,
        s1=S1Result(
            order_a=order(chosen),
            order_b=order(other or chosen),
            confidence_a=confidence,
            confidence_b=1.0,
            notes_contradict=contradict,
            suspected_instruction=instruction,
            enough_evidence=enough,
        ),
        true_candidate_id=ITEM.candidate(LOW),
    )


def tuned(*cases: Judged) -> tuple[float, float, float, float]:
    """The four thresholds of the router that are chosen for these cases."""
    before = Thresholds(check=0.35)
    found = tune_router(cases, thresholds=before, limits=Limits())
    assert found.check == before.check
    return (
        found.confidence,
        found.notes_contradict,
        found.suspected_instruction,
        found.enough_evidence,
    )


# Safer is a higher value for confidence and evidence, and a lower one for the two suspicions.
SAFEST = (0.95, 0.05, 0.05, 0.95)


def test_the_grid() -> None:
    assert tuple(n / 20 for n in range(1, 20)) == GRID


def test_without_a_reason_to_choose_the_safest_values_win() -> None:
    assert tuned(judged()) == SAFEST


def test_fewest_uncaught_mistakes_first() -> None:
    """One mistake at 0.9 is worth asking about nine right answers."""
    assert tuned(judged(right=False, confidence=0.9), *[judged(confidence=0.6)] * 9) == SAFEST


def test_then_fewest_escalations_and_then_the_safer_value() -> None:
    # Over 0.7 catches the mistake, and 0.72 with it. Over 0.9 would ask about one more.
    cases = (
        judged(right=False, confidence=0.7),
        judged(confidence=0.72),
        judged(confidence=0.9),
    )

    assert tuned(*cases) == (0.9, *SAFEST[1:])


@pytest.mark.parametrize(
    ("mistake", "right", "expected"),
    [
        # 0.3 is not over 0.3, and 0.6 is.
        ({"contradict": 0.6}, {"contradict": 0.3}, (0.95, 0.3, 0.05, 0.95)),
        ({"instruction": 0.6}, {"instruction": 0.3}, (0.95, 0.05, 0.3, 0.95)),
        # 0.7 is not under 0.7, and 0.4 is.
        ({"enough": 0.4}, {"enough": 0.7}, (0.95, 0.05, 0.05, 0.7)),
    ],
)
def test_each_threshold_is_chosen_with_the_routers_own_borders(
    mistake: dict[str, float], right: dict[str, float], expected: tuple[float, ...]
) -> None:
    assert tuned(judged(right=False, **mistake), judged(**right)) == expected


def test_a_mistake_that_is_caught_anyway_does_not_count() -> None:
    """The two orders differ, so this mistake is sent on whatever the thresholds are."""
    assert tuned(judged(right=False, confidence=0.7, other=OPEN), judged(confidence=0.6)) == (
        0.6,
        *SAFEST[1:],
    )


def test_a_mistake_that_no_value_catches_does_not_escalate_the_rest() -> None:
    assert tuned(judged(right=False), judged(confidence=0.6)) == (0.6, *SAFEST[1:])


def test_equal_choices_are_settled_in_the_order_of_the_settings() -> None:
    """Confidence or contradiction catches the mistake, each with one right case beside it."""
    cases = (
        judged(right=False, confidence=0.5, contradict=0.5),
        judged(confidence=0.5),
        judged(contradict=0.5),
    )

    assert tuned(*cases) == (0.95, 0.5, 0.05, 0.95)


# The check


def scores(right: Sequence[float], wrong: Sequence[float]) -> list[tuple[float, bool]]:
    """First proposals: the check's score, and whether the proposal was right."""
    return [(score, True) for score in right] + [(score, False) for score in wrong]


@pytest.mark.parametrize(
    ("right", "wrong", "expected"),
    [
        # One false alarm in ten is allowed. 0.9 is not under 0.9.
        ([0.45, *[0.9] * 9], [0.5, 0.42], 0.9),
        # One in nine is more than 10%.
        ([0.45, *[0.9] * 8], [0.5, 0.42], 0.45),
        # Two in twenty, and not three.
        ([0.45, 0.45, 0.65, *[0.9] * 17], [0.6, 0.8], 0.65),
        # Nothing to catch: the safer value.
        ([0.7] * 5, [], 0.7),
        # Nothing right: no false alarms.
        ([], [0.5], 0.95),
        # Refused by code, whatever Jev says: false alarms at every threshold.
        ([0.0, *[0.9] * 9], [0.4], 0.9),
        ([0.0, 0.0, *[0.9] * 10], [0.4], None),
    ],
)
def test_the_check_catches_most_at_ten_percent_false_alarms(
    right: list[float], wrong: list[float], expected: float | None
) -> None:
    assert tune_check(scores(right, wrong)) == expected


# The command


def development_world(world: World) -> World:
    """Twelve cases whose System 1 was sure of itself, except about its one mistake."""
    items = [Item(f"right-{n}", "short", LOW) for n in range(10)]
    items += [Item("mistake", "short", LOW), Item("passed", "short", LOW)]
    write_folder(world.data, development=items, test=[Item("hidden", "short", FEE)])
    flows = {item.name: Flow(s1=LOW, confidence=0.98) for item in items}
    for n in range(9):  # asked all the same: the first proposal was right, and the check liked it
        flows[f"right-{n}"] = Flow(
            s1=LOW, confidence=0.98, reasons=("notes_contradict",), offers=(Offer(LOW, 0.8),)
        )
    flows["mistake"] = Flow(s1=FEE, confidence=0.62)
    # This proposal was wrong and scored 0.55, so a threshold over that would have caught it.
    flows["passed"] = Flow(
        s1=LOW, confidence=0.7, reasons=("low_confidence",), offers=(Offer(FEE, 0.55),)
    )
    with world.writing() as session:
        rows = Rows(session, split="development")
        rows.run("both", 0, [(item, flows[item.name]) for item in items])
        # A failure teaches nothing, and an earlier evaluation neither.
        old = Rows(session, split="development", manifest_hash="b" * 64, prefix="old")
        old.number = -10
        old.run("both", 0, [(item, Flow(s1=FEE, confidence=0.9)) for item in items])
    return world


def test_the_command_prints_the_settings_to_use(world: World) -> None:
    """Over 0.62 catches the mistake; at 0.7 `passed` is not asked about. 0.8 passes 0.8."""
    done = development_world(world).eval("tune")

    assert done.code == 0, done.err
    assert dict(re.findall(r"^(THRESHOLDS__\w+)=(\S+)$", done.out, re.MULTILINE)) == {
        "THRESHOLDS__CONFIDENCE": "0.7",
        "THRESHOLDS__NOTES_CONTRADICT": "0.05",
        "THRESHOLDS__SUSPECTED_INSTRUCTION": "0.05",
        "THRESHOLDS__ENOUGH_EVIDENCE": "0.95",
        "THRESHOLDS__CHECK": "0.8",
    }
    assert_private(done.out + done.err)


def test_nothing_that_is_printed_while_tuning_depends_on_the_test_split(world: World) -> None:
    development_world(world)
    before = [world.eval("tune"), world.eval("report", "--split", "development")]
    truth = world.data / "truth.jsonl"
    text = truth.read_text(encoding="utf-8")
    hidden = Item("hidden", "short", FEE)
    changed = text.replace(hidden.candidate(FEE), hidden.candidate(LOW))
    assert changed != text
    truth.write_bytes(changed.encode())
    (world.data / "cases" / "test.jsonl").unlink()

    after = [world.eval("tune"), world.eval("report", "--split", "development")]

    assert [done.code for done in before] == [0, 0], before
    assert after == before


def test_the_truth_is_given_one_split_at_a_time(world: World) -> None:
    ours, hidden = Item("ours", "short", LOW), Item("hidden", "short", FEE)
    write_folder(world.data, development=[ours], test=[hidden])

    assert truth_of("development", world.data) == {ours.id: ours.truth("development")}
    assert truth_of("test", world.data) == {hidden.id: hidden.truth("test")}


def test_nothing_else_loads_the_truth() -> None:
    """`load_truth` gives both splits, so only `truth_of` may call it."""
    tree = ast.parse(Path(evaluate.__file__).read_text(encoding="utf-8"))
    users = [
        getattr(node, "name", type(node).__name__)
        for node in tree.body
        if not isinstance(node, ast.Import | ast.ImportFrom)
        for inner in ast.walk(node)
        if "load_truth" in (getattr(inner, "id", ""), getattr(inner, "attr", ""))
    ]
    assert users == ["truth_of"]
    command = Path(evaluate.__file__).with_name("cli") / "eval.py"
    assert "load_truth" not in command.read_text(encoding="utf-8")


def test_tuning_asks_for_no_truth_of_the_test_split(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    development_world(world)
    asked = []

    def noted(split: str, *arguments: object, **named: object) -> object:
        asked.append(split)
        return truth_of(split, *arguments, **named)

    monkeypatch.setattr(evaluate, "truth_of", noted)
    assert world.eval("tune").code == 0
    assert world.eval("report", "--split", "development").code == 0

    assert set(asked) == {"development"}


def test_there_is_nothing_to_tune_without_a_development_run(world: World) -> None:
    done = world.eval("tune")

    assert (done.code, done.out) == (1, "")
    assert done.err.startswith("recon: ") and done.err.count("\n") == 1
