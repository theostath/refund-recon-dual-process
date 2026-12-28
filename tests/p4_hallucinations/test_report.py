"""The figures and texts of `recon eval quality` about hallucinations, and the freeze (AC-P9)."""

import json
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from p4_judge import (
    ITEMS,
    LIVE,
    NO_STATEMENT,
    OPTIONS,
    SUPPORTED,
    UNSUPPORTED,
    Jev,
    answer_as,
    audit_file,
    change_audit,
    label_all,
)
from p4_support import Seen, called, entry, item, quality, said, start, write
from t15_cases import write_folder
from t15_fake import SCRIPTS
from t15_rows import SNAPSHOT, Flow
from t15_world import World, assert_private
from test_rules import solved

import recon
from recon import store
from recon.evaluate import build_manifest
from recon.hallucinations import THRESHOLD

ONE, TWO = item("one"), item("two")
WRONG = "It was €254.60 on 13 April, and €254.50 for PERSON_9 (refund-0badc0de), after 11 days."
RIGHT = "It was €254.50 on 12 April."


# The audit's figures


def audited(world: World) -> dict[str, Any]:
    """The audit in the report."""
    found: dict[str, Any] = entry(world)["audit"]
    return found


def first_of(planted: bool, count: int) -> Callable[[dict[str, Any]], bool]:
    """Picks this many sentences, planted or real ones."""
    left = [count]

    def pick(one: dict[str, Any]) -> bool:
        if bool(one["planted"]) is not planted or not left[0]:
            return False
        left[0] -= 1
        return True

    return pick


def answers(world: World, *, missed: int, alarms: int) -> None:
    """Let Jev miss this many planted mistakes, and flag this many real sentences."""
    miss, alarm = first_of(True, missed), first_of(False, alarms)
    answer_as(world, lambda one: not miss(one) if one["planted"] else alarm(one))


@pytest.mark.parametrize(
    ("missed", "alarms", "passes"),
    [
        (0, 0, True),
        (4, 6, True),  # 70.3% and 70.9% at the lower ends
        (5, 0, False),  # 66.4%
        (0, 7, False),  # 68.1%
        (5, 7, False),
        (30, 40, False),
    ],
)
def test_the_rate_is_shown_only_if_both_lower_ends_are_at_least_70(
    judged: World, missed: int, alarms: int, passes: bool
) -> None:
    change_audit(judged, label_all)
    answers(judged, missed=missed, alarms=alarms)

    found = audited(judged)

    assert (found["real"], found["planted"], found["labelled"], found["judged"]) == (40, 30, 70, 70)
    for name, count, of in (("detected", 30 - missed, 30), ("false_alarms", alarms, 40)):
        low, high = solved(count, of)
        assert found[name] == {
            "count": count,
            "of": of,
            "low": pytest.approx(low, abs=1e-6),
            "high": pytest.approx(high, abs=1e-6),
        }
    lower_ends = (found["detected"]["low"], 1 - found["false_alarms"]["high"])
    assert (min(lower_ends) >= 0.7) is passes
    assert found["passed"] is passes
    judge = entry(judged)["judge"]
    assert judge["unsupported"] == (alarms if passes else None)
    assert (judge["no_statement"] is not None) is passes


def test_the_person_decides_what_is_unsupported(judged: World) -> None:
    """Not the program that planted it: the person can find a real sentence wrong, and a planted
    one right or without a fact."""
    pick_real, pick_planted = first_of(False, 10), first_of(True, 6)

    def change(found: dict[str, Any]) -> None:
        label_all(found)
        for one in found["sentences"]:
            if pick_real(one):
                one["label"] = "not_supported"
            elif pick_planted(one):
                one["label"] = "no_statement"

    change_audit(judged, change)
    answers(judged, missed=0, alarms=0)  # Jev flags the planted ones, and only them

    found = audited(judged)

    assert (found["detected"]["count"], found["detected"]["of"]) == (24, 34)
    assert (found["false_alarms"]["count"], found["false_alarms"]["of"]) == (6, 36)
    assert found["passed"] is False


@pytest.mark.parametrize("labelled", [0, 1, 69])
def test_without_every_label_there_is_no_rate(judged: World, labelled: int) -> None:
    def change(found: dict[str, Any]) -> None:
        label_all(found)
        for one in found["sentences"][labelled:]:
            one["label"] = None

    change_audit(judged, change)
    answers(judged, missed=0, alarms=0)

    found = audited(judged)

    assert (found["labelled"], found["passed"]) == (labelled, False)
    assert found["detected"]["of"] + found["false_alarms"]["of"] == labelled
    if labelled == 0:
        nothing = {"count": 0, "of": 0, "low": None, "high": None}
        assert found["detected"] == found["false_alarms"] == nothing
    assert entry(judged)["judge"]["unsupported"] is None


def test_without_every_answer_of_jev_there_is_no_rate(judged: World) -> None:
    change_audit(judged, label_all)
    answers(judged, missed=0, alarms=0)
    assert audited(judged)["passed"] is True
    one = next(one for one in audit_file(judged)["sentences"] if one["planted"])
    columns = store.attempts.c
    with judged.writing() as session:
        session.execute(
            sa.update(store.attempts)
            .where(columns.workflow_id.endswith(f"{one['run_id']}:{one['case_id']}"))
            .where(columns.purpose == "judge", columns.turn == 1)
            .values(status="failed", response=None)
        )

    found = audited(judged)

    assert (found["labelled"], found["judged"], found["passed"]) == (70, 69, False)


def test_too_few_sentences_cannot_pass(world: World, jev: Jev) -> None:
    """Two right ones of two prove nothing."""
    with world.writing() as session:
        seen = [Seen(ONE, (said("PERSON_1 rang. It is so.", about=ONE),))]
        write(start(world, session=session), "both", 0, seen)
    jev.rule = lambda text: (
        UNSUPPORTED if "PERSON" in text and "PERSON_1 " not in text else SUPPORTED
    )
    assert world.eval("judge", *LIVE).code == 0
    change_audit(world, label_all)

    found = audited(world)

    assert (found["real"], found["planted"]) == (1, 1)
    assert (found["detected"]["count"], found["false_alarms"]["count"]) == (1, 0)
    assert found["passed"] is False


@pytest.mark.parametrize(
    ("values", "unsupported", "no_statement"),
    [
        (SUPPORTED, 0, 0),
        (UNSUPPORTED, 175, 0),
        (NO_STATEMENT, 0, 175),
        ((1 - THRESHOLD, THRESHOLD, 0.0), 175, 0),
        ((0.0, THRESHOLD - 0.01, 1.01 - THRESHOLD), 0, 175),
        ((1.01 - THRESHOLD, THRESHOLD - 0.01, 0.0), 0, 0),
    ],
)
def test_what_an_answer_of_jev_counts_as(
    judged: World, values: tuple[float, float, float], unsupported: int, no_statement: int
) -> None:
    """The answers about all 175 sentences that are not in the audit."""
    change_audit(judged, label_all)
    answers(judged, missed=0, alarms=0)
    kept = {
        (f"{one['run_id']}:{one['case_id']}", f"sentence_{one['number']}")
        for one in audit_file(judged)["sentences"]
        if not one["planted"]
    }
    columns = store.attempts.c
    with judged.writing() as session:
        query = sa.select(columns.id, columns.workflow_id, columns.response)
        for row in session.execute(query.where(columns.purpose == "judge", columns.turn == 0)):
            place = ":".join(row.workflow_id.split(":")[3:])
            for name, answer in row.response["answers"].items():
                if (place, name) not in kept:
                    answer["probabilities"] = dict(zip(OPTIONS, values, strict=True))
                    answer["choice"] = OPTIONS[values.index(max(values))]
            change = sa.update(store.attempts).where(columns.id == row.id)
            session.execute(change.values(response=row.response))

    found = entry(judged)["judge"]

    assert (found["sentences"], found["left_out"], found["not_judged"]) == (215, 0, 0)
    assert (found["unsupported"], found["no_statement"]) == (unsupported, no_statement)


def test_the_judge_compares_no_arms(judged: World) -> None:
    """D-19: Jev has already filtered what `both` gives."""
    assert set(entry(judged)["judge"]) == {
        "proposals",
        "not_judged",
        "sentences",
        "left_out",
        "unsupported",
        "no_statement",
    }


# One audit serves the evaluations that were judged with the same rules


def add_test_split(world: World, jev: Jev) -> None:
    """The test split ran, under other thresholds, and was judged."""
    hidden = item("hidden")
    write_folder(world.data, development=ITEMS, test=(hidden,))
    with world.writing() as session:
        rows = start(world, split="test", session=session)
        rows.number = 500
        write(rows, "both", 0, [Seen(hidden, (said("So it was.", about=hidden),))])
    jev.rule = lambda _sentence: UNSUPPORTED
    done = world.eval("judge", "--split", "test", *LIVE)
    assert done.code == 0, done


def test_the_audit_of_development_speaks_for_the_test_split(judged: World, jev: Jev) -> None:
    change_audit(judged, label_all)
    answers(judged, missed=0, alarms=0)
    add_test_split(judged, jev)

    found = entry(judged, "test")

    assert found["manifest_hash"] != entry(judged)["manifest_hash"]
    assert found["audit"] == audited(judged)
    assert found["audit"]["manifest_hash"] == entry(judged)["manifest_hash"]
    assert (found["judge"]["sentences"], found["judge"]["unsupported"]) == (1, 1)


def test_an_audit_of_other_rules_speaks_for_nobody(judged: World, jev: Jev) -> None:
    """The wording, the threshold or the splitter was changed between the two."""
    change_audit(judged, label_all)
    answers(judged, missed=0, alarms=0)
    add_test_split(judged, jev)
    change_audit(judged, lambda found: found.update(rules="0" * 64))

    found = entry(judged, "test")

    assert found["audit"] is None
    assert found["judge"]["unsupported"] is None


# The text


ROWS = {
    "Outputs with any of these": "1 of 2",
    "Claims refused by code": "0 of 2",
    "Candidates not listed": "0 of 2",
    "Tool calls for IDs outside the case": "0 of 0",
    "Amounts not shown": "1 of 3",
    "Dates not shown": "1 of 2",
    "Day counts not shown": "1 of 1",
    "IDs not shown": "1 of 1",
    "Placeholders not shown": "1 of 1",
}


def section(text: str, split: str = "development") -> str:
    """The part about the hallucinations of a split."""
    (found,) = [
        part
        for part in text.split("\n## ")[1:]
        if part.startswith("Hallucinations") and split in part.splitlines()[0]
    ]
    return found


def cells(text: str) -> dict[str, dict[str, str]]:
    """The rows of the only table of a section."""
    lines = [
        [cell.strip() for cell in line.strip("|").split("|")]
        for line in text.splitlines()
        if line.startswith("|")
    ]
    return {row[0]: dict(zip(lines[0][1:], row[1:], strict=True)) for row in lines[2:]}


@pytest.fixture
def example(world: World) -> World:
    """Both arms with System 2. `both` revised its wrong output."""
    with world.writing() as session:
        rows = start(world, session=session)
        wrong, right = said(WRONG, about=ONE), said(RIGHT, about=TWO)
        write(rows, "system2", 0, [Seen(ONE, (wrong,)), Seen(TWO, (right,))])
        revised = (wrong, said(RIGHT, about=ONE, revision=1))
        old = Seen(TWO, (right,), reduced=False)
        lost = Seen(item("lost"), (called("payment-0badc0de"),) * 2, cause="tool_violations")
        write(rows, "both", 0, [Seen(ONE, revised), old, lost])
    return world


def test_the_table_has_every_kind_for_both_arms_first_and_final(example: World) -> None:
    text = section(example.eval("quality").out)
    found = cells(text)

    columns = [
        f"{name}, {part}" for name in ("System 2 only", "Both") for part in ("first", "final")
    ]
    assert list(next(iter(found.values()))) == columns
    assert {name: found[name][columns[0]] for name in ROWS} == ROWS
    assert {name: found[name][columns[1]] for name in ROWS} == ROWS
    assert found["Outputs with any of these"][columns[2]] == "1 of 1"
    assert found["Outputs with any of these"][columns[3]] == "0 of 1"
    assert found["Tool calls for IDs outside the case"][columns[3]] == "2 of 2"
    assert found["Amounts not shown"][columns[2]] == "1 of 2"
    assert found["Amounts not shown"][columns[3]] == "0 of 1"
    assert found["Case-runs without an output"][columns[2]] == "1"
    assert found["Case-runs not measured"][columns[2]] == "1"
    assert found["Case-runs not measured"][columns[0]] == "0"


def test_the_section_names_what_it_pools_and_what_it_cannot_see(example: World) -> None:
    done = example.eval("quality")
    text = section(done.out)

    before = text[: text.index("\n|")]
    assert entry(example)["manifest_hash"] in before
    assert "Runs pooled: 2." in before
    assert "anthropic/claude-haiku-5.5, low effort" in before
    words = " ".join(text.split())
    assert "tied to the wrong record" in words  # the blind spot of D-18
    assert "by chance" in words  # a sum
    assert "sum that is rounded to the euro" in words  # it is counted although it can be right
    assert "03/14/2026" in words  # and some forms are not read
    assert "not measured" in words  # the judge
    assert done.out.index("## Latency") < done.out.index("## Hallucinations")


def test_a_database_from_before_says_not_measured(world: World) -> None:
    with world.writing() as session:
        rows = start(world, session=session)
        write(rows, "system2", 0, [Seen(ONE, (said(WRONG, about=ONE),))])
        session.execute(sa.text("DROP TABLE reductions"))

    done = world.eval("quality")

    assert (done.code, done.err) == (0, "")
    found = cells(section(done.out))
    assert {found[name]["System 2 only, first"] for name in ROWS} == {"not measured"}
    assert found["Case-runs not measured"]["System 2 only, first"] == "1"
    with world.engine().connect() as connection:
        assert "reductions" not in sa.inspect(connection).get_table_names()


def test_an_evaluation_of_system_1_alone_has_nothing_to_count(world: World) -> None:
    """D-22: it writes no text."""
    with world.writing() as session:
        start(world, session=session).run("system1", 0, [(ONE, Flow(s1="refund_too_high"))])

    assert entry(world)["arms"] == []
    assert entry(world)["judge"] is None
    assert "not measured" in section(world.eval("quality").out)


def test_the_judge_without_an_audit_in_words(judged: World) -> None:
    text = " ".join(section(judged.eval("quality").out).split())

    assert "0 of 70" in text, "the labels so far"
    assert "215 sentences" in text
    assert "sentences are not supported" not in text


def test_the_judge_after_an_audit_that_passed_in_words(judged: World) -> None:
    change_audit(judged, label_all)
    answers(judged, missed=4, alarms=6)

    text = " ".join(section(judged.eval("quality").out).split())

    assert "26 of 30" in text and "70.3% to 94.7%" in text
    assert "6 of 40" in text and "7.1% to 29.1%" in text
    assert "95% confidence" in text
    assert "6 of 215 sentences are not supported" in text


def test_an_audit_that_failed_hides_the_rate_and_says_why(judged: World) -> None:
    change_audit(judged, label_all)
    answers(judged, missed=5, alarms=3)

    text = " ".join(section(judged.eval("quality").out).split())

    assert "25 of 30" in text and "3 of 40" in text
    assert "70%" in text
    assert "sentences are not supported" not in text
    data = json.loads(judged.eval("quality", "--json").out)
    assert data["hallucinations"][0]["judge"]["unsupported"] is None


@pytest.mark.parametrize("option", [(), ("--json",)])
def test_the_report_is_about_no_single_case(judged: World, option: tuple[str, ...]) -> None:
    change_audit(judged, label_all)

    done = judged.eval("quality", *option)

    assert (done.code, done.err) == (0, "")
    assert_private(done.out)
    run = judged.rows(store.runs)[0]["id"]
    for private in (run, "PERSON_", "form K", "rang on", "whole payment", "€345.70", "refund-"):
        assert private not in done.out, private
    assert done.out.isascii()


@pytest.mark.parametrize("option", [(), ("--json",)])
def test_a_wrong_output_is_not_quoted(example: World, option: tuple[str, ...]) -> None:
    done = example.eval("quality", *option)

    assert_private(done.out)
    for private in ("254", "13 April", "PERSON_", "0badc0de"):
        assert private not in done.out.replace(entry(example)["manifest_hash"], ""), private


def test_the_json_is_the_report_and_the_report_writes_nothing(judged: World) -> None:
    before = {p: p.read_bytes() for p in judged.database.parent.glob("audit-*")}

    done = judged.eval("quality", "--json")

    assert json.loads(done.out) == quality(judged)
    assert set(quality(judged)) == {"latency", "hallucinations"}
    assert {p: p.read_bytes() for p in judged.database.parent.glob("audit-*")} == before


def test_without_the_folder_there_is_no_audit(judged: World) -> None:
    """`build_quality(session)` alone is how P3 calls it."""
    from recon.evaluation_quality import build_quality

    with store.read_session(judged.engine()) as session:
        (found,) = build_quality(session)["hallucinations"]

    assert found["audit"] is None
    assert found["judge"]["sentences"] == 215


# The freeze


def test_the_rules_are_frozen_and_the_figures_are_not(tmp_path: Path) -> None:
    """A-16: the wording, the threshold and the splitter cannot change after the audit."""
    source = tmp_path / "source"
    ignored = shutil.ignore_patterns("__pycache__")
    shutil.copytree(Path(recon.__file__).parent, source, ignore=ignored)
    data = write_folder(tmp_path / "data", development=(ONE,), test=(TWO,))
    before = build_manifest(SNAPSHOT, data_dir=data, source_dir=source)

    assert "hallucinations.py" in before["sources"]
    assert "evaluation_quality.py" not in before["sources"]
    rules, figures = source / "hallucinations.py", source / "evaluation_quality.py"
    figures.write_bytes(figures.read_bytes() + b"\n# changed\n")
    assert build_manifest(SNAPSHOT, data_dir=data, source_dir=source) == before
    rules.write_bytes(rules.read_bytes() + b"\n# changed\n")
    assert build_manifest(SNAPSHOT, data_dir=data, source_dir=source) != before


def test_no_unfrozen_file_words_the_judge(judged: World) -> None:
    """Everything that decides an answer is in the frozen module."""
    package = Path(recon.__file__).parent
    audit = audit_file(judged)

    assert (
        audit["rules"]
        == build_manifest(SNAPSHOT, data_dir=judged.data)["sources"]["hallucinations.py"]
    )
    for name in ("evaluation_quality.py", "cli/eval.py"):
        text = (package / name).read_text(encoding="utf-8")
        for word in ("Choice(", "criteria", "re.split", "THRESHOLD ="):
            assert word not in text, (name, word)


# What a real worker saves


@pytest.mark.integration
def test_a_real_evaluation_can_be_counted_and_judged(worlds: Any, jev: Jev) -> None:  # noqa: ANN401
    """The worker's own rows, and not those that these tests write."""
    world: World = worlds(development=[SCRIPTS[name].item for name in ("fix", "retreat")])
    done = world.start("run", "--repeats", "1", "--live", "--max-usd", "1").done()
    assert done.code == 0, done

    found = entry(world)

    assert [row["arm"] for row in found["arms"]] == ["system2", "both"]
    for row in found["arms"]:
        assert (row["case_runs"], row["without_output"], row["not_measured"]) == (2, 0, 0)
        for part in (row["first"], row["final"]):
            assert (part["outputs"], part["with_any"]) == (2, 0)
            assert part["kinds"]["claim"] == {"unsupported": 0, "of": 2}
    assert world.eval("judge", *LIVE).code == 0
    assert jev.asked() == [["EXPLANATION-MARKER"]] * 4
