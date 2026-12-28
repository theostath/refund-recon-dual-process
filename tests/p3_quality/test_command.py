"""`recon eval quality`, its Markdown, the test report of A-6, and the freeze."""

import json
import shutil
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from p3_support import (
    HAIKU,
    A,
    B,
    add_call,
    calls_of,
    cases_of,
    drop_call_times,
    evaluation,
    quality,
    sections,
    table,
    time_case,
)
from t15_cases import Item, write_folder
from t15_fake import SCRIPTS
from t15_results import FEE, LOW, UNSURE
from t15_rows import SNAPSHOT, Flow, Offer, Rows
from t15_world import OPENROUTER_KEY, TYPESAFE_KEY, Done, World, assert_private

import recon
from recon import store
from recon.evaluate import build_manifest, manifest_hash

ONE = Item("one", "short", LOW)
HIDDEN = Item("hidden", "short", LOW)
HOME = r"C:\Users\<user>\notes.txt"
ASKED = Flow(s1=FEE, reasons=UNSURE, offers=(Offer(LOW),))


@pytest.fixture
def example(world: World) -> World:
    """Development with one case-run and 59 ranked calls of System 2, two of them timeouts; then
    the test split with three calls."""
    with world.writing() as session:
        run = evaluation(session, A).run("both", 0, [(ONE, ASKED)])
        time_case(session, run, ONE.id, [250, 1_234, 500])
        ask: dict[str, Any] = {"model": HAIKU, "purpose": "system2"}
        for _ in range(56):
            add_call(session, run, 2_000, **ask)
        for _ in range(2):
            add_call(session, run, 60_001, "timeout", **ask)
        # A provider can repeat anything in its errors.
        error = f"{HOME} {TYPESAFE_KEY} {OPENROUTER_KEY} {ONE.id}"
        for outcome in ("http_error", "http_error", "http_error", "broken_answer", "no_answer"):
            add_call(session, run, 5, outcome, error=error, **ask)
        add_call(session, run, status="started", finished_at=None, **ask)
        rows = evaluation(session, B, split="test", number=10)
        for repeat in range(3):
            add_call(session, rows.run("system1", repeat, []), 90)
    return world


def assert_one_line(done: Done) -> None:
    """A refusal: one line on stderr, and nothing else."""
    assert (done.code, done.out) == (1, ""), done
    assert done.err.startswith("recon: ") and done.err.count("\n") == 1, done.err
    assert_private(done.err)


def dump(world: World) -> dict[str, list[str]]:
    """Every row of every table that is there."""
    with world.engine().connect() as connection:
        names = sa.inspect(connection).get_table_names()
        return {
            name: list(
                map(repr, connection.execute(sa.select(sa.text("*")).select_from(sa.table(name))))
            )
            for name in names
        }


# What it shows


def test_the_json_is_the_report(example: World) -> None:
    done = example.eval("quality", "--json")

    assert (done.code, done.err) == (0, "")
    with store.read_session(example.engine()) as session:
        expected = quality(session)
    assert json.loads(done.out) == expected
    assert [entry["split"] for entry in expected["latency"]] == ["test", "development"]


def test_the_text_has_every_figure(example: World) -> None:
    """System 2: 1,234 once, 2,000 in 56 calls, and two timeouts. Of 59 calls, p95 is number 57,
    the last that was answered, and its upper bound is number 59."""
    done = example.eval("quality")

    assert (done.code, done.err) == (0, "")
    assert done.out.startswith("# ") and done.out.endswith("\n")
    assert "95% confidence" in done.out
    test, development = (
        next(one for one in sections(done.out) if manifest in one) for manifest in (B, A)
    )
    assert done.out.index(B) < done.out.index(A)
    assert "test" in test.splitlines()[0]
    assert "development" in development.splitlines()[0]
    for text, runs in ((test, 3), (development, 1)):
        before = text[: text.index("\n|")]
        assert HAIKU in before and "low effort" in before
        assert f"Runs pooled: {runs}." in before

    calls = table(development, "Model and purpose")
    assert list(calls) == [
        "anthropic/claude-haiku-5.5, system2",
        "jev-1.16.0, check",
        "jev-1.16.0, system1",
    ]
    assert calls["anthropic/claude-haiku-5.5, system2"] == {
        "Model and purpose": "anthropic/claude-haiku-5.5, system2",
        "Calls": "59",
        "Cases": "2",
        "At once": "1",
        "p50": "2.000 s",
        "p95": "2.000 s",
        "p95 upper bound": "60 s or more",
        "p99": "too few",
        "p99 upper bound": "no upper bound",
        "Slowest": "60 s or more",
        "Timed out": "2",
        "HTTP errors": "3",
        "Broken answers": "1",
        "No answer": "1",
        "Interrupted": "1",
        "No time saved": "0",
    }
    row = table(test, "Model and purpose")["jev-1.16.0, system1"]
    assert (row["Calls"], row["p50"], row["p95"]) == ("3", "0.090 s", "too few")


def test_the_text_says_what_the_figures_leave_open(example: World) -> None:
    """Repeats of a case are alike, so the bounds are less sure than independent calls make them."""
    words = " ".join(example.eval("quality").out.split())

    assert "95% confidence if the calls are independent" in words
    assert "less sure if repeats of a case are pooled" in words
    assert "even if it was given up earlier" in words
    assert "Invalid case-runs are counted but not ranked" in words
    assert "once an arm has run their case" in words


def test_the_text_has_the_cases(world: World) -> None:
    with world.writing() as session:
        run = evaluation(session).run("both", 0, [(ONE, ASKED)])
        time_case(session, run, ONE.id, [250, 1_234, 500])

    done = world.eval("quality")

    assert table(done.out, "Arm") == {
        "Both": {
            "Arm": "Both",
            "Case-runs": "1",
            "Cases": "1",
            "At once": "1",
            "p50": "1.984 s",
            "p95": "too few",
            "p95 upper bound": "no upper bound",
            "p99": "too few",
            "p99 upper bound": "no upper bound",
            "Slowest": "1.984 s",
            "Invalid": "0",
            "Unfinished": "0",
            "No time saved": "0",
        }
    }


def test_a_row_without_times_has_dashes(world: World) -> None:
    """An evaluation from before P3; the command does not add the table."""
    with world.writing() as session:
        evaluation(session).run("system1", 0, [(ONE, Flow(s1=LOW))])
        drop_call_times(session)
    before = dump(world)

    done = world.eval("quality")

    assert (done.code, done.err) == (0, "")
    row = table(done.out, "Model and purpose")["jev-1.16.0, system1"]
    names = ("Calls", "p50", "p95", "p99", "Slowest", "No time saved")
    assert [row[name] for name in names] == ["0", "-", "too few", "too few", "-", "1"]
    assert "call_times" not in before
    assert dump(world) == before


@pytest.mark.parametrize("option", [(), ("--json",)])
def test_no_output_is_about_a_single_case(example: World, option: tuple[str, ...]) -> None:
    done = example.eval("quality", *option)

    assert done.code == 0
    assert_private(done.out + done.err)
    # A path, a run's ID and an attempt's ID.
    for private in ("notes.txt", "development-aaaa", "call-"):
        assert private not in done.out


# How it works


def test_it_needs_no_key_no_data_and_no_manifest(example: World) -> None:
    """Without the data folder it cannot have looked at a case or at the truth."""
    with_all = example.eval("quality")
    shutil.rmtree(example.data)
    before = dump(example)

    done = example.eval("quality", MODEL_MODE="replay", TYPESAFE_API_KEY="", OPENROUTER_API_KEY="")

    assert done.code == 0
    assert done == with_all
    assert dump(example) == before


@pytest.mark.parametrize(("name", "option"), [("q.md", ()), ("q.json", ("--json",))])
def test_a_file_has_the_same_as_the_screen(
    example: World, name: str, option: tuple[str, ...]
) -> None:
    path = example.folder / "new" / name
    shown = example.eval("quality", *option)

    done = example.eval("quality", *option, "--out", str(path))

    assert done.code == 0, done.err
    assert path.read_bytes().decode() == shown.out
    assert "\r" not in shown.out
    assert_private(done.out + done.err)
    assert str(example.folder) not in done.out + done.err


def test_a_file_that_cannot_be_written(example: World) -> None:
    assert example.eval("quality").code == 0
    assert_one_line(example.eval("quality", "--out", str(example.folder)))


def _nothing(_world: World) -> None:
    """No database at all."""


def _empty_file(world: World) -> None:
    """A process was killed before it made the tables."""
    world.database.parent.mkdir(parents=True)
    world.database.write_bytes(b"")


def _no_rows(world: World) -> None:
    """The tables, and nothing in them."""
    world.engine()


def _nothing_live(world: World) -> None:
    """A run with a replayed call only, and a live call outside an evaluation."""
    with world.writing() as session:
        run = evaluation(session).run("system1", 0, [])
        add_call(session, run, mode="replay")
    world.spend(1_000)


def _damaged(world: World) -> None:
    """A file that is no database."""
    world.database.parent.mkdir(parents=True)
    world.database.write_bytes(b"this is no database\n" * 100)


@pytest.mark.parametrize("option", [(), ("--json",)])
@pytest.mark.parametrize("prepare", [_nothing, _empty_file, _no_rows, _nothing_live, _damaged])
def test_without_a_measured_call_one_line_says_so(
    world: World, prepare: Callable[[World], None], option: tuple[str, ...]
) -> None:
    prepare(world)

    def files() -> set[Path]:
        return {path for path in world.folder.rglob("*") if "sqlite-" not in path.name}

    before = files()

    done = world.eval("quality", *option, "--out", str(world.folder / "out" / "q"))

    assert_one_line(done)
    assert files() == before


def test_options_that_do_not_go_together(example: World) -> None:
    assert example.eval("quality").code == 0
    done = example.eval("quality", "--live", "--max-usd", "1")
    assert (done.code, done.out) == (2, "")
    assert example.eval("tune", "--json").code == 2


# The test report (A-6)


@pytest.fixture
def measured(worlds: Callable[..., World]) -> World:
    """Both splits ran, and the manifest of the test split is there."""
    world = worlds(development=(ONE,), test=(HIDDEN,))
    manifest = build_manifest(SNAPSHOT, data_dir=world.data)
    world.manifest.parent.mkdir(parents=True)
    world.manifest.write_bytes(json.dumps(manifest).encode())
    with world.writing() as session:
        for split, item in (("development", ONE), ("test", HIDDEN)):
            rows = Rows(session, split=split, manifest_hash=manifest_hash(manifest))
            rows.run("system2", 0, [(item, Flow(offers=(Offer(LOW),)))])
    return world


def reports(world: World, split: str) -> tuple[str, dict[str, Any], str]:
    """The report as text and as JSON, and what was said beside each."""
    text = world.eval("report", "--split", split)
    data = world.eval("report", "--split", split, "--json")
    assert (text.code, data.code) == (0, 0), text.err + data.err
    assert text.err == data.err
    return text.out, json.loads(data.out), text.err


@pytest.mark.parametrize("content", [None, b"not JSON\n", b'{"version": 1, "data": {}}\n'])
def test_a_report_of_data_that_was_not_compared_says_so_itself(
    measured: World, content: bytes | None
) -> None:
    """The line on stderr is lost once the report is a file."""
    measured.manifest.unlink()
    if content is not None:
        measured.manifest.write_bytes(content)

    text, data, said = reports(measured, "test")

    assert data["data_compared"] is False
    assert "could not be compared" in text[: text.index("## Verdict")]
    assert "could not be compared" in said
    path = measured.folder / "report.md"
    assert measured.eval("report", "--split", "test", "--out", str(path)).code == 0
    assert path.read_bytes().decode() == text
    assert_private(text + json.dumps(data))


def test_a_report_of_compared_data_has_no_warning(measured: World) -> None:
    text, data, said = reports(measured, "test")

    assert data["data_compared"] is True
    assert "could not be compared" not in text
    assert said == ""


def test_a_development_report_compares_nothing(measured: World) -> None:
    measured.manifest.unlink()

    text, data, said = reports(measured, "development")

    assert "data_compared" in data and data["data_compared"] is None
    assert "could not be compared" not in text
    assert said == ""


# The freeze

# What the manifest froze before P3. P1 and P2 may add files of their own.
FROZEN = {
    "_providers.py",
    "baselines.py",
    "check.py",
    "config.py",
    "domain.py",
    "evaluate.py",
    "evaluation_base.py",
    "evaluation_live.py",
    "facts.py",
    "guardrails.py",
    "models.py",
    "router.py",
    "store.py",
    "system1.py",
    "system2.py",
    "worker.py",
    "workflows.py",
}
NOT_FROZEN = {"audit.py", "clients.py", "outbox.py", "supervisor.py", "evaluation_quality.py"}


def test_the_latency_report_is_not_frozen_and_all_else_is_as_before(tmp_path: Path) -> None:
    """It only reads what was measured, so it may change after the freeze."""
    source = tmp_path / "source"
    ignored = shutil.ignore_patterns("__pycache__")
    shutil.copytree(Path(recon.__file__).parent, source, ignore=ignored)
    data = write_folder(tmp_path / "data", development=(ONE,), test=(HIDDEN,))
    path = source / "evaluation_quality.py"
    assert path.is_file(), "the module does not exist"
    before = build_manifest(SNAPSHOT, data_dir=data, source_dir=source)
    names = set(before["sources"])

    assert names >= FROZEN
    assert not names & NOT_FROZEN
    path.write_bytes(path.read_bytes() + b"\n# changed\n")
    assert build_manifest(SNAPSHOT, data_dir=data, source_dir=source) == before

    (source / "evaluation_more.py").write_bytes(b"")  # a file that nobody has named
    after = build_manifest(SNAPSHOT, data_dir=data, source_dir=source)
    assert set(after["sources"]) == names | {"evaluation_more.py"}


# A real evaluation


@pytest.mark.integration
def test_a_real_evaluation_saves_the_time_of_every_call(worlds: Callable[..., World]) -> None:
    """The worker, the baseline and all three arms, on a database from before P3."""
    world = worlds(development=[SCRIPTS[name].item for name in ("sure", "fix")])
    with world.writing() as session:
        drop_call_times(session)

    done = world.start("run", "--repeats", "1", "--live", "--max-usd", "1").done()
    assert done.code == 0, done

    asked = Counter(row["purpose"] for row in world.log() if row["what"] == "request")
    assert set(asked) == {"system1", "system2", "check", "baseline"}
    shown = world.eval("quality", "--json")
    assert shown.code == 0, shown.err
    (entry,) = json.loads(shown.out)["latency"]
    assert (entry["split"], entry["runs"]) == ("development", 3)
    found = calls_of(entry)
    assert {purpose: row["calls"] for (_, purpose), row in found.items()} == asked
    for row in found.values():
        assert (row["without_time"], row["interrupted"]) == (0, 0)
        assert row["cases"] == (1 if row["purpose"] == "check" else 2)
        assert 0 <= row["p50"]["ms"] <= row["slowest"]["ms"] < 60_000
    arms = cases_of(entry)
    assert list(arms) == ["system1", "system2", "both"]
    assert {row["case_runs"] for row in arms.values()} == {2}
