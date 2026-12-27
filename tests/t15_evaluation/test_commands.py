"""`recon eval report`, and the cap on what a real run may spend."""

import json
from collections.abc import Callable

import pytest
from t15_fake import SCRIPTS
from t15_results import LOW, ONE
from t15_rows import Flow, Offer, Rows
from t15_world import World, assert_private

from recon import store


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
