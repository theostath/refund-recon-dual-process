"""`recon eval report`, and the cap on what a real run may spend."""

import json
from collections.abc import Callable

import pytest
from t15_cases import Item
from t15_fake import SCRIPTS
from t15_results import LOW, ONE
from t15_rows import Flow, Offer, Rows
from t15_world import World, assert_private

from recon import store
from recon.config import Settings
from recon.evaluate import build_manifest, manifest_hash

SNAPSHOT = Settings().snapshot()
HIDDEN = Item("hidden", "short", LOW)


@pytest.fixture
def small(worlds: Callable[..., World]) -> World:
    """One development case that ran once."""
    world = worlds(development=(ONE,))
    with world.writing() as session:
        rows = Rows(session, split="development")
        rows.run("system2", 0, [(ONE, Flow(offers=(Offer(LOW),)))])
    return world


def test_the_report_is_text_or_json(small: World) -> None:
    text = small.eval("report", "--split", "development")
    data = small.eval("report", "--split", "development", "--json")

    assert (text.code, data.code) == (0, 0), text.err + data.err
    assert text.out.startswith("# ")
    assert json.loads(data.out)["arms"]["system2"]["labels"]["correct"] == 1
    assert_private(text.out + data.out)


@pytest.mark.parametrize(("name", "option"), [("report.md", ()), ("report.json", ("--json",))])
def test_a_file_has_the_same_as_the_screen(
    small: World, name: str, option: tuple[str, ...]
) -> None:
    path = small.folder / "new" / name
    shown = small.eval("report", "--split", "development", *option)

    done = small.eval("report", "--split", "development", *option, "--out", str(path))

    assert done.code == 0, done.err
    content = path.read_bytes().decode()
    assert content == shown.out
    assert "\r" not in content
    assert_private(done.out + done.err)


def test_the_newest_evaluation_of_the_split_is_shown(small: World) -> None:
    with small.writing() as session:
        rows = Rows(session, split="development", manifest_hash="b" * 64)
        rows.number = 100
        rows.run("system1", 0, [(ONE, Flow(s1=LOW))])

    done = small.eval("report", "--split", "development", "--json")

    assert set(json.loads(done.out)["arms"]) == {"system1"}


def test_there_is_no_report_without_a_run(small: World) -> None:
    done = small.eval("report", "--split", "test")

    assert (done.code, done.out) == (1, "")
    assert done.err.startswith("recon: ") and done.err.count("\n") == 1


# The data of the test split


@pytest.fixture
def measured(worlds: Callable[..., World]) -> World:
    """The test split ran under the manifest that is in the file."""
    world = worlds(development=(ONE,), test=(HIDDEN,))
    manifest = build_manifest(SNAPSHOT, data_dir=world.data)
    world.manifest.parent.mkdir(parents=True)
    world.manifest.write_bytes(json.dumps(manifest).encode())
    with world.writing() as session:
        rows = Rows(session, manifest_hash=manifest_hash(manifest))
        rows.run("system2", 0, [(HIDDEN, Flow(offers=(Offer(LOW),)))])
    return world


SHOW = ("report", "--split", "test")


def test_the_report_of_unchanged_data_has_nothing_to_say(measured: World) -> None:
    """Settings may have changed since, and a checkout may have other line endings."""
    path = measured.data / "truth.jsonl"
    path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))

    done = measured.eval(*SHOW, THRESHOLDS__CHECK="0.55")

    assert (done.code, done.err) == (0, "")
    assert done.out.startswith("# ")


@pytest.mark.parametrize("option", [(), ("--json",)])
def test_no_report_about_the_test_split_from_changed_data(
    measured: World, option: tuple[str, ...]
) -> None:
    """Labels are worked out from the files as they are now."""
    for name in ("truth.jsonl", "cases/test.jsonl"):
        path = measured.data / name
        path.write_bytes(path.read_bytes() + b"\n")
    out = measured.folder / "report.out"

    for done in (measured.eval(*SHOW, *option), measured.eval(*SHOW, *option, "--out", str(out))):
        assert (done.code, done.out) == (1, "")
        assert done.err.startswith("recon: ") and done.err.count("\n") == 1
        assert "truth.jsonl" in done.err and "cases/test.jsonl" in done.err
        assert "development.jsonl" not in done.err
        assert_private(done.err)
    assert not out.exists()


def test_a_file_too_many_or_too_few_is_changed_data_too(measured: World) -> None:
    more = measured.data / "cases" / "more.jsonl"
    more.write_bytes(b"{}\n")
    done = measured.eval(*SHOW)
    assert (done.code, done.out) == (1, "")
    assert "cases/more.jsonl" in done.err

    more.unlink()
    assert measured.eval(*SHOW).code == 0
    (measured.data / "index.json").unlink()
    done = measured.eval(*SHOW)
    assert (done.code, done.out) == (1, "")


@pytest.mark.parametrize("content", [None, b"not JSON\n", b"[]\n", b'{"version": 1, "data": {}}\n'])
def test_without_its_manifest_the_report_says_that_the_data_is_not_compared(
    measured: World, content: bytes | None
) -> None:
    """The file is gone, damaged, or about another evaluation; the data has changed as well."""
    measured.manifest.unlink()
    if content is not None:
        measured.manifest.write_bytes(content)
    path = measured.data / "composition.json"
    path.write_bytes(path.read_bytes() + b"\n")

    done = measured.eval(*SHOW, "--json")

    assert done.code == 0, done.err
    assert json.loads(done.out)["arms"]["system2"]["labels"]["correct"] == 1
    assert done.err.startswith("recon: ") and done.err.count("\n") == 1
    assert "could not be compared" in done.err
    assert_private(done.err)


def test_a_development_report_is_not_about_the_manifest(small: World) -> None:
    """It is made while data and prompts still change."""
    assert small.eval("report", "--split", "development").err == ""


@pytest.mark.integration
def test_the_maximum_is_that_of_this_command(worlds: Callable[..., World]) -> None:
    """Two processes at once: 0.4 of a cent is enough for one call of System 2 and not for two,
    whatever was spent before. A call reserves some 0.3 of a cent, and really costs 0.006."""
    fresh, used = (worlds(development=(SCRIPTS["sure"].item,)) for _ in range(2))
    used.spend(1_000_000_000)
    options = ("--split", "development", "--arms", "system2", "--repeats", "1", "--live")
    processes = [w.start("run", *options, "--max-usd", "0.004") for w in (fresh, used)]
    low = worlds(development=(SCRIPTS["sure"].item,))
    processes.append(low.start("run", *options, "--max-usd", "0.002"))

    enough, after_others, too_little = [process.done() for process in processes]

    assert (enough.code, after_others.code) == (0, 0), (enough, after_others)
    assert too_little.code == 1, too_little
    assert low.log() == [row for row in low.log() if row["what"] == "truth"]
    assert low.rows(store.attempts) == []
    assert [item["cause"] for item in low.rows(store.review_items)] == ["budget"]
    # Nothing was known about the calls of this model, and the end must not promise too much.
    assert "twice" in too_little.out
    assert "what has ended" not in too_little.err
    assert "finished case-runs are not paid for again" in too_little.err
    assert "budget" in too_little.err
