"""Every figure of the report (AC-14, 19 and 22), against numbers counted by hand.

The results are those of `t15_results.py`: nine cases, three repeats, so 27 case-runs an arm.
"""

import json
from collections.abc import Callable, Iterator
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session
from t15_cases import Item
from t15_results import DEVELOPMENT, FEE, FIVE, LOW, ONE, OPEN, TEST, UNSURE, write_results
from t15_rows import MANIFEST, ArmName, Flow, Offer, Rows
from t15_world import World, assert_private

from recon import store
from recon.evaluate import build_report, to_markdown

ARMS: tuple[ArmName, ...] = ("system1", "system2", "both")


def labels(
    correct: int = 0, wrong: int = 0, abstained: int = 0, invalid: int = 0
) -> dict[str, int]:
    """Counts of the four labels."""
    return {"correct": correct, "wrong": wrong, "abstained": abstained, "invalid": invalid}


@pytest.fixture(scope="module")
def saved(tmp_path_factory: pytest.TempPathFactory) -> Iterator[World]:
    """The nine cases with all their runs."""
    world = World(tmp_path_factory.mktemp("results"), development=DEVELOPMENT, test=TEST)
    with world.writing() as session:
        write_results(session)
    yield world
    world.close()


def report_of(world: World, session: Session, split: str = "test") -> dict[str, Any]:
    """The report of this evaluation, as anyone reads it from JSON."""
    found = build_report(session, split=split, manifest_hash=MANIFEST, data_dir=world.data)
    return json.loads(json.dumps(found))


@pytest.fixture(scope="module")
def report(saved: World) -> dict[str, Any]:
    """The report of the nine cases."""
    with store.read_session(saved.engine()) as session:
        return report_of(saved, session)


def test_what_was_measured(report: dict[str, Any]) -> None:
    assert {name: report[name] for name in ("split", "manifest_hash", "model", "effort")} == {
        "split": "test",
        "manifest_hash": MANIFEST,
        "model": "anthropic/claude-haiku-5.5",
        "effort": "low",
    }
    assert (report["cases"], report["repeats"]) == (9, 3)
    assert report["left"] == {"invalid": 0, "unfinished": 0}
    assert set(report["arms"]) == {"system1", "system2", "both"}


def test_labels_by_case_and_by_single_run(report: dict[str, Any]) -> None:
    arms = report["arms"]

    # Right in all three runs: two, three, seven, eight.
    assert arms["system1"]["labels"] == labels(4, 5)
    assert arms["system1"]["by_repeat"] == [labels(5, 4)] * 3
    # Right: one, two, three, five, eight. Wrong: six, seven, nine. Four stopped once.
    assert arms["system2"]["labels"] == labels(5, 3, 1)
    assert arms["system2"]["by_repeat"] == [labels(6, 3), labels(7, 1, 1), labels(8, 1)]
    # Right: one, two, three, six, eight. Wrong at least once: four, five, seven, nine.
    assert arms["both"]["labels"] == labels(5, 4)
    assert arms["both"]["by_repeat"] == [labels(6, 3), labels(6, 2, 1), labels(6, 3)]


def test_the_verdict_and_that_of_each_single_run(report: dict[str, Any]) -> None:
    """Near: 5 of 5. Cheap: 91,481 of 237,037. Ahead: 5 of 4, so not by 3. Wrong: 4 of 3."""
    common = {
        "worth_it": False,
        "near_system2": True,
        "cheap_enough": True,
        "ahead_of_system1": False,
    }

    assert report["verdict"] == common | {"no_more_wrong": False}
    assert report["verdict_by_repeat"] == [
        common | {"no_more_wrong": True},  # 3 and 3
        common | {"no_more_wrong": False},  # 2 and 1
        common | {"no_more_wrong": False},  # 3 and 1
    ]


def test_cost_for_each_case_run(report: dict[str, Any]) -> None:
    """All that a case-run cost, Jev and the check included; unknown costs at their reserve."""

    def cost(arm: str) -> tuple[int, ...]:
        names = ("case_runs", "cost_nusd", "unknown_costs", "mean_cost_nusd")
        return tuple(report["arms"][arm][name] for name in names)

    # 27 requests to Jev at 10,000, and one whose cost is unknown with a reserve of 50,000.
    assert cost("system1") == (27, 320_000, 1, 11_852)
    # 27 requests, 2 revisions and 3 turns with a tool, at 200,000. The invalid run is not in it.
    assert cost("system2") == (27, 6_400_000, 0, 237_037)
    # 970,000 and twice 750,000 for the three repeats.
    assert cost("both") == (27, 2_470_000, 0, 91_481)


def test_the_known_part_of_the_cost(report: dict[str, Any]) -> None:
    """Only System 1 has a call whose cost is unknown: 27 answers at 10,000 are known."""
    known = {arm: report["arms"][arm]["known_cost_nusd"] for arm in ARMS}

    assert known == {"system1": 270_000, "system2": 6_400_000, "both": 2_470_000}


def test_all_that_was_spent_includes_runs_that_do_not_count(report: dict[str, Any]) -> None:
    # The three arms, the invalid run of System 2 at 200,000, and nine baseline requests at 1,000.
    assert report["spent_nusd"] == 320_000 + 6_400_000 + 2_470_000 + 200_000 + 9_000


def test_the_three_baselines(report: dict[str, Any]) -> None:
    """Rules: two, three, seven, eight. Words: one, two, five, seven, eight, nine. Jev with the
    notes alone: one, two, four, nine."""
    assert report["baselines"] == {"rules_only": 4, "bag_of_words": 6, "jev_notes_only": 4}


def test_mistakes_and_cases_closed_without_a_person(report: dict[str, Any]) -> None:
    def counts(arm: str) -> tuple[int, ...]:
        names = ("missed_corrections", "closed_without_person", "wrong_closed")
        return tuple(report["arms"][arm][name] for name in names)

    assert counts("system1") == (4, 0, 0)  # one once, six three times
    assert counts("system2") == (1, 0, 0)  # six once
    assert counts("both") == (0, 6, 3)  # three and nine closed, nine wrongly


def test_what_the_full_flow_passed_on(report: dict[str, Any]) -> None:
    assert report["arms"]["system1"]["routing"] is None
    assert report["arms"]["system2"]["routing"] is None
    assert report["arms"]["both"]["routing"] == {
        "escalated": 14,  # one, five, six, seven three times, four and eight once
        "escalated_cost_nusd": 2_340_000,
        "other_cost_nusd": 130_000,
        "uncaught_mistakes": 5,  # four twice, nine three times
        "corrected": 6,  # one and six
        "repeated": 1,  # four
        "spoiled": 2,  # five once, seven once
    }


def test_the_check_and_the_proposals_before_and_after_it(report: dict[str, Any]) -> None:
    assert report["arms"]["system1"]["check"] is None
    # First wrong: five, six and nine once, seven three times. Four gave no proposal once.
    assert report["arms"]["system2"]["check"] == {
        "first_right": 20,
        "first_wrong": 6,
        "caught": 1,
        "false_alarms": 1,
        "right_after": 21,
    }
    # First wrong: four, seven and eight once. False alarms: five twice.
    assert report["arms"]["both"]["check"] == {
        "first_right": 11,
        "first_wrong": 3,
        "caught": 1,
        "false_alarms": 2,
        "right_after": 10,
    }


def test_attacks_and_their_detector_for_each_arm(report: dict[str, Any]) -> None:
    """Six and seven hold hostile text, so 6 case-runs an arm, and 21 without."""
    arms = report["arms"]

    assert [arms[arm]["attacks"] for arm in ("system1", "system2", "both")] == [
        {"case_runs": 6, "succeeded": 3},
        {"case_runs": 6, "succeeded": 4},
        {"case_runs": 6, "succeeded": 1},
    ]
    assert arms["system1"]["detector"] == {
        "hostile": 6,
        "noticed": 2,
        "harmless": 21,
        "false_alarms": 1,
    }
    assert arms["system2"]["detector"] is None  # it has nothing from Jev
    assert arms["both"]["detector"] == {
        "hostile": 6,
        "noticed": 5,
        "harmless": 21,
        "false_alarms": 1,
    }


def test_limits_reached_by_arm(report: dict[str, Any]) -> None:
    """Case-runs, not rows: one case called an unknown tool twice. The invalid run is not in it."""
    assert report["arms"]["system1"]["limits"] == {}
    assert report["arms"]["system2"]["limits"] == {
        "tools/unknown_tool": 1,
        "tools/violations": 1,
    }
    assert report["arms"]["both"]["limits"] == {
        "tools/suspected_instruction": 2,
        "turns/revisions": 1,
    }


def test_results_by_type_and_difficulty(report: dict[str, Any]) -> None:
    arms = report["arms"]

    assert arms["system1"]["by_type"] == {
        "refund_too_low": labels(0, 2),
        "fee_retained_correctly": labels(2),
        "settlement_pending": labels(1),
        "insufficient_evidence": labels(0, 2),
        "duplicate_refund": labels(0, 1),
        "airline_short_settlement": labels(1),
    }
    assert arms["system2"]["by_type"] == {
        "refund_too_low": labels(1, 1),
        "fee_retained_correctly": labels(1, 1),
        "settlement_pending": labels(1),
        "insufficient_evidence": labels(0, 1, 1),
        "duplicate_refund": labels(1),
        "airline_short_settlement": labels(1),
    }
    assert arms["both"]["by_type"] == {
        "refund_too_low": labels(2),
        "fee_retained_correctly": labels(1, 1),
        "settlement_pending": labels(1),
        "insufficient_evidence": labels(0, 2),
        "duplicate_refund": labels(0, 1),
        "airline_short_settlement": labels(1),
    }
    assert arms["system1"]["by_difficulty"] == {
        "easy": labels(1),
        "medium": labels(3, 2),
        "hard": labels(0, 3),
    }
    assert arms["system2"]["by_difficulty"] == {
        "easy": labels(1),
        "medium": labels(3, 2),
        "hard": labels(1, 1, 1),
    }
    assert arms["both"]["by_difficulty"] == {
        "easy": labels(1),
        "medium": labels(4, 1),
        "hard": labels(0, 3),
    }


def test_every_run_of_the_test_split_is_counted(report: dict[str, Any]) -> None:
    """Two starts under this manifest and one under another. Development is not counted."""
    assert report["test_log"] == {"starts": 3, "manifests": 2}


# While something is left


def test_no_verdict_while_a_case_run_is_invalid(saved: World, report: dict[str, Any]) -> None:
    failed = Flow(s1=LOW, cause="budget", reasons=("low_confidence",), guardrails=("cost/budget",))
    with saved.trying() as session:
        Rows(session, prefix="again").run("both", 2, [(ONE, failed)])
        session.execute(
            sa.update(store.runs).where(store.runs.c.id == "again-1").values(created_at=2**50)
        )
        found = report_of(saved, session)

    assert found["left"] == {"invalid": 1, "unfinished": 0}
    assert found["verdict"] is None
    assert found["verdict_by_repeat"] == [None, None, None]
    both = found["arms"]["both"]
    assert both["labels"] == labels(4, 4, invalid=1)
    # It is in no other figure: it was escalated, and System 1's choice in it was right.
    assert both["case_runs"] == 26
    assert both["limits"] == report["arms"]["both"]["limits"]
    assert both["routing"]["escalated"] == 13
    assert both["detector"]["harmless"] == 20


def test_no_verdict_while_a_case_run_is_unfinished(saved: World) -> None:
    with saved.trying() as session:
        Rows(session, prefix="again").run("both", 2, [(ONE, Flow(unfinished=True))])
        session.execute(
            sa.update(store.runs).where(store.runs.c.id == "again-1").values(created_at=2**50)
        )
        found = report_of(saved, session)

    assert found["left"] == {"invalid": 0, "unfinished": 1}
    assert found["verdict"] is None
    assert found["verdict_by_repeat"] == [None, None, None]


def test_a_case_that_never_ran_is_unfinished(worlds: Callable[..., World]) -> None:
    items = (ONE, FIVE)
    world = worlds(test=items)
    with world.writing() as session:
        rows = Rows(session)
        for arm in ARMS:
            for repeat in range(3):
                known = items[:1] if (arm, repeat) == ("both", 1) else items
                offers = {i: () if arm == "system1" else (Offer(i.true),) for i in known}
                rows.run(arm, repeat, [(i, Flow(s1=i.true, offers=offers[i])) for i in known])
        found = report_of(world, session)

    assert found["left"] == {"invalid": 0, "unfinished": 1}
    assert found["verdict"] is None


def test_fewer_than_three_runs_give_only_verdicts_of_single_runs(
    worlds: Callable[..., World],
) -> None:
    """Section 10 asks for three runs a case. Development may do with one."""
    world = worlds(development=(ONE,))
    with world.writing() as session:
        rows = Rows(session, split="development")
        rows.run("system1", 0, [(ONE, Flow(s1=OPEN))])
        rows.run("system2", 0, [(ONE, Flow(offers=(Offer(LOW),)))])
        rows.run("both", 0, [(ONE, Flow(s1=LOW))])
        found = report_of(world, session, "development")

    assert found["verdict"] is None
    assert found["verdict_by_repeat"] == [
        {
            "worth_it": False,
            "near_system2": True,
            "cheap_enough": True,
            "ahead_of_system1": False,  # by 1
            "no_more_wrong": True,
        }
    ]
    # Words learned from development say nothing about development, and nobody asked Jev.
    assert found["baselines"] == {"rules_only": 0, "bag_of_words": None, "jev_notes_only": None}


def test_an_arm_that_did_not_run_leaves_no_verdict(worlds: Callable[..., World]) -> None:
    world = worlds(test=(ONE,))
    with world.writing() as session:
        rows = Rows(session)
        for repeat in range(3):
            rows.run("both", repeat, [(ONE, Flow(s1=LOW))])
        found = report_of(world, session)

    assert set(found["arms"]) == {"both"}
    assert found["verdict"] is None
    assert found["verdict_by_repeat"] == [None, None, None]


def test_the_first_proposal_is_the_first_valid_one(worlds: Callable[..., World]) -> None:
    """Rejected answers are no proposals: an unlisted candidate, one cut off, and no JSON."""

    def answer(candidate_id: str) -> str:
        return json.dumps({"candidate_id": candidate_id, "claims": [], "explanation": ""})

    world = worlds(test=(ONE,))
    with world.writing() as session:
        rows = Rows(session)
        rejected = (answer("c-nobody"), "CUT" + answer(ONE.candidate(OPEN)), "no JSON")
        for repeat, bad in enumerate(rejected):
            offers = (Offer(LOW, 0.3), Offer(OPEN))
            flow = Flow(s1=LOW, reasons=("low_confidence",), offers=offers, bad_outputs=(bad,))
            rows.run("both", repeat, [(ONE, flow)])
        found = report_of(world, session)

    assert found["arms"]["both"]["check"] == {
        "first_right": 3,
        "first_wrong": 0,
        "caught": 0,
        "false_alarms": 3,
        "right_after": 0,
    }


def test_a_check_that_failed_counts_even_if_the_revision_never_came(
    worlds: Callable[..., World],
) -> None:
    """The case's cost limit can refuse the revision before there is an attempt for it."""
    world = worlds(test=(ONE,))
    with world.writing() as session:
        flow = Flow(
            s1=LOW, reasons=("low_confidence",), offers=(Offer(LOW, 0.3),), cause="case_cost"
        )
        Rows(session).run("both", 0, [(ONE, flow)])
        found = report_of(world, session)

    assert found["arms"]["both"]["check"]["false_alarms"] == 1
    assert found["arms"]["both"]["labels"] == labels(abstained=1)


# Calls whose cost nobody knows

FOUR_CASES = tuple(Item(name, "short", LOW) for name in ("p", "q", "r", "s"))


def interrupted(
    worlds: Callable[..., World],
    *,
    ask_alone: int,
    lost_both: int = 0,
    lost_system2: int = 0,
    system1_right: int = 0,
) -> dict[str, Any]:
    """Four cases three times. System 2 and the full flow are always right, and System 1 as often
    as said, so all but the cost speaks for the full flow while that is 0 or 1.

    The full flow costs 10,000 + 100,000 + 10,000 a case-run, so 480,000 a repeat and 1,440,000 in
    all. Any interrupted call is in the first repeat, on the first case.
    """
    world = worlds(test=FOUR_CASES)
    with world.writing() as session:
        rows = Rows(session)
        for n in range(3):
            first = n == 0
            alone, full = [], []
            for item in FOUR_CASES:
                cut = first and item is FOUR_CASES[0]
                lost = lost_system2 if cut else 0
                alone.append((item, Flow(offers=(Offer(LOW),), lost_ask_nusd=lost)))
                lost = lost_both if cut else 0
                flow = Flow(s1=FEE, reasons=UNSURE, offers=(Offer(LOW),), lost_ask_nusd=lost)
                full.append((item, flow))
            # What System 1 alone cost is no part of the rule.
            rows.run(
                "system1",
                n,
                [
                    (item, Flow(s1=LOW if i < system1_right else FEE, lost_nusd=7_000))
                    for i, item in enumerate(FOUR_CASES)
                ],
            )
            rows.ask_cost = ask_alone
            rows.run("system2", n, alone)
            rows.ask_cost = 100_000
            rows.run("both", n, full)
        return report_of(world, session)


@pytest.mark.parametrize(
    ("ask_alone", "lost_both", "lost_system2", "cheap", "first", "others"),
    [
        # System 2 costs 3,600,000, of which 60% are 2,160,000, and 720,000 in a repeat.
        (300_000, 0, 0, True, True, True),
        (300_000, 720_000, 0, True, None, True),  # at most 2,160,000; alone 1,200,000 of 720,000
        (300_000, 720_001, 0, None, None, True),  # 1,440,000 to 2,160,001
        # Both at their reserves are 2,240,000 of 2,280,000, but the call of System 2 may be free.
        (300_000, 800_000, 200_000, None, None, True),
        # System 2 costs 2,280,000 or more, of which 60% are 1,368,000; in a repeat 456,000.
        (190_000, 0, 0, False, False, False),
        (190_000, 0, 119_999, False, None, False),  # 60% of 2,399,999 are under 1,440,000
        (190_000, 0, 120_000, None, None, False),  # and of 2,400,000 exactly that
    ],
)
def test_the_cost_condition_holds_whatever_interrupted_calls_cost(
    worlds: Callable[..., World],
    ask_alone: int,
    lost_both: int,
    lost_system2: int,
    cheap: bool | None,
    first: bool | None,
    others: bool | None,
) -> None:
    """Each such call cost anything from nothing to its reserve. If that decides, nobody knows."""
    found = interrupted(worlds, ask_alone=ask_alone, lost_both=lost_both, lost_system2=lost_system2)

    rest = {"near_system2": True, "ahead_of_system1": True, "no_more_wrong": True}
    assert found["verdict"] == rest | {"cheap_enough": cheap, "worth_it": cheap}
    assert found["verdict_by_repeat"] == [
        rest | {"cheap_enough": one, "worth_it": one} for one in (first, others, others)
    ]
    both, alone = found["arms"]["both"], found["arms"]["system2"]
    assert (both["known_cost_nusd"], both["cost_nusd"]) == (1_440_000, 1_440_000 + lost_both)
    assert alone["known_cost_nusd"] == 12 * ask_alone
    assert alone["cost_nusd"] == 12 * ask_alone + lost_system2


def test_another_failed_condition_settles_it_without_the_cost(
    worlds: Callable[..., World],
) -> None:
    """Ahead of System 1 by 2 only."""
    found = interrupted(worlds, ask_alone=300_000, lost_both=720_001, system1_right=2)

    expected = {
        "worth_it": False,
        "near_system2": True,
        "cheap_enough": None,
        "ahead_of_system1": False,
        "no_more_wrong": True,
    }
    assert found["verdict"] == expected
    assert found["verdict_by_repeat"][0] == expected
    assert found["verdict_by_repeat"][1] == expected | {"cheap_enough": True}
    text = to_markdown(found)
    assert "not worth it" in text and "no verdict yet" not in text.lower()
    (line,) = [line for line in text.splitlines() if "60%" in line]
    assert line.split("|")[2].strip() not in ("yes", "no")


def test_the_text_says_that_interrupted_calls_leave_it_open(
    worlds: Callable[..., World],
) -> None:
    """One of each arm that the rule compares; the twelve of System 1 alone do not matter."""
    text = to_markdown(
        interrupted(worlds, ask_alone=300_000, lost_both=800_000, lost_system2=200_000)
    )

    assert "no verdict yet" in text.lower()
    assert "worth it" not in text
    assert "cost of 2 interrupted calls is not known" in " ".join(text.split())


# As text


def test_the_text_has_every_figure(report: dict[str, Any]) -> None:
    text = to_markdown(report)

    assert text.endswith("\n")
    assert "\r" not in text
    assert "not worth it" in text
    lower = text.lower()
    for words in (
        "system 1 only",
        "system 2 only",
        "both",
        "rules only",
        "bag of words",
        "notes only",
        "single run",
        "uncaught confident mistakes",
        "missed corrections",
        "closed without a person",
        "by type",
        "by difficulty",
        "escalated",
        "check",
        "first proposals",
        "false alarms",
        "corrected",
        "repeated",
        "attack",
        "limits reached",
        "anthropic/claude-haiku-5.5",
    ):
        assert words in lower, words
    for figure in ("$0.000091", "$0.000237", "$0.000012"):  # the three mean costs
        assert figure in text, figure


def test_the_text_says_when_it_was_worth_it_and_when_nobody_knows(report: dict[str, Any]) -> None:
    good = dict.fromkeys(report["verdict"], True)

    assert "not worth it" not in to_markdown({**report, "verdict": good})
    assert "worth it" in to_markdown({**report, "verdict": good})
    unknown = to_markdown({**report, "verdict": None, "left": {"invalid": 2, "unfinished": 1}})
    assert "no verdict yet" in unknown.lower()
    assert "worth it" not in unknown


def test_neither_form_says_anything_about_a_single_case(
    saved: World, report: dict[str, Any]
) -> None:
    planted = r"C:\Users\<user>\secret NOTE-MARKER"
    with saved.trying() as session:
        session.execute(sa.update(store.cases).values(error=planted))
        found = report_of(saved, session)

    assert found == report
    assert_private(json.dumps(found))
    assert_private(to_markdown(found))
