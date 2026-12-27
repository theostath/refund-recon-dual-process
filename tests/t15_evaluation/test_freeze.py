"""The manifest that a run of the test split needs (section 10, "Freeze", and AC-23)."""

import hashlib
import json
import shutil
from collections.abc import Callable, Iterator, Mapping
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest
from t15_cases import Item, write_folder
from t15_results import LOW, OPEN
from t15_rows import Flow, Offer, Rows
from t15_world import World

import recon
from recon import store
from recon.config import Settings
from recon.evaluate import (
    build_manifest,
    is_committed,
    manifest_differences,
    manifest_hash,
)

SNAPSHOT = Settings().snapshot()
PACKAGE = Path(recon.__file__).parent
PROMPTS = ("check.py", "guardrails.py", "system1.py", "system2.py")
# At least these decide what is proposed, or how it is counted.
SOURCES = (
    "_providers.py",
    "baselines.py",
    "check.py",
    "config.py",
    "domain.py",
    "evaluate.py",
    "facts.py",
    "guardrails.py",
    "models.py",
    "router.py",
    "system1.py",
    "system2.py",
    "workflows.py",
)
DATA = (
    "cases/clear.jsonl",
    "cases/development.jsonl",
    "cases/test.jsonl",
    "composition.json",
    "hashes.json",
    "index.json",
    "truth.jsonl",
)
ONE = Item("one", "short", LOW)
HIDDEN = Item("hidden", "short", LOW)


@pytest.fixture
def places(tmp_path: Path) -> dict[str, Path]:
    """A copy of the program's files and a small data folder."""
    shutil.copytree(PACKAGE, tmp_path / "source", ignore=shutil.ignore_patterns("__pycache__"))
    write_folder(tmp_path / "data", development=(ONE,), test=(HIDDEN,))
    return {"source_dir": tmp_path / "source", "data_dir": tmp_path / "data"}


def leaves(value: Mapping[str, Any], path: tuple[str, ...] = ()) -> Iterator[tuple[str, ...]]:
    """The path of every single setting."""
    for name, item in value.items():
        if isinstance(item, Mapping):
            yield from leaves(item, (*path, name))
        else:
            yield (*path, name)


SETTINGS = list(leaves(SNAPSHOT.model_dump(mode="json")))


def test_what_is_in_it(places: dict[str, Path]) -> None:
    found = build_manifest(SNAPSHOT, **places)

    assert set(found) == {"version", "snapshot", "prompts", "sources", "data"}
    assert found["snapshot"] == SNAPSHOT.model_dump(mode="json")
    assert set(found["prompts"]) == set(PROMPTS)
    assert set(SOURCES) <= set(found["sources"])
    assert set(found["data"]) == set(DATA)
    for name, digest in found["data"].items():
        content = (places["data_dir"] / name).read_bytes()
        assert digest == hashlib.sha256(content).hexdigest()
    assert json.loads(json.dumps(found)) == found
    assert manifest_differences(found, deepcopy(found)) == []


def test_pages_and_the_demo_can_change_after_the_freeze(places: dict[str, Path]) -> None:
    names = build_manifest(SNAPSHOT, **places)["sources"]

    assert not [
        name
        for name in names
        if name.startswith(("console/", "interfaces/", "cli/", "demo")) or "\\" in name
    ]


def test_it_names_no_folder_of_this_machine(places: dict[str, Path]) -> None:
    text = json.dumps(build_manifest(SNAPSHOT, **places))

    assert str(places["data_dir"].parent.name) not in text
    assert "\\" not in text and ":/" not in text


@pytest.mark.parametrize("path", SETTINGS, ids=".".join)
def test_any_changed_setting_is_a_difference(path: tuple[str, ...]) -> None:
    saved = {"version": 1, "snapshot": SNAPSHOT.model_dump(mode="json")} | {
        part: {} for part in ("prompts", "sources", "data")
    }
    current = deepcopy(saved)
    place = current["snapshot"]
    for name in path[:-1]:
        place = place[name]
    place[path[-1]] = f"{place[path[-1]]}1"

    found = manifest_differences(saved, current)

    assert len(found) == 1
    assert path[-1] in found[0]
    assert manifest_hash(saved) != manifest_hash(current)


def test_any_changed_file_is_a_difference(places: dict[str, Path]) -> None:
    before = build_manifest(SNAPSHOT, **places)
    files = [("source_dir", name) for name in SOURCES] + [("data_dir", name) for name in DATA]
    for folder, name in files:
        path = places[folder] / name
        content = path.read_bytes()
        path.write_bytes(content + b"\n# changed\n")
        after = build_manifest(SNAPSHOT, **places)
        path.write_bytes(content)

        found = manifest_differences(before, after)
        assert found, name
        assert all(name in line for line in found), (name, found)
        assert manifest_hash(before) != manifest_hash(after), name
        if name in PROMPTS:
            assert before["prompts"][name] != after["prompts"][name]


def test_a_new_data_file_is_a_difference(places: dict[str, Path]) -> None:
    before = build_manifest(SNAPSHOT, **places)
    (places["data_dir"] / "cases" / "more.jsonl").write_bytes(b"{}\n")

    after = build_manifest(SNAPSHOT, **places)

    assert manifest_differences(before, after)
    assert manifest_differences(after, before)


HOME = r"C:\Users\<user>\notes.txt"
KEY = "sk-or-v1-planted"


@pytest.mark.parametrize(
    "place", [(), ("snapshot",), ("snapshot", "system2"), ("data",), ("data", "truth.jsonl")]
)
def test_a_name_that_only_the_saved_manifest_has_is_not_shown(
    places: dict[str, Path], place: tuple[str, ...]
) -> None:
    """A damaged file can hold anything. Names that the program makes itself are safe."""
    current = build_manifest(SNAPSHOT, **places)
    saved = deepcopy(current)
    group = saved
    for name in place:
        if not isinstance(group[name], dict):
            group[name] = {}  # a file with things in it instead of a hash
        group = group[name]
    group |= {HOME: "0", KEY: {"deep": "0"}}

    found = manifest_differences(saved, current)

    assert sum("an unknown entry" in line for line in found) == 2
    text = "\n".join(found)
    for planted in (HOME, "notes.txt", KEY, "deep"):
        assert planted not in text


def test_the_hashes_are_the_same_on_windows_and_linux(places: dict[str, Path]) -> None:
    """A checkout may have CRLF, and a folder lists its files in any order."""
    before = build_manifest(SNAPSHOT, **places)
    for folder in places.values():
        for path in folder.rglob("*"):
            if path.suffix in (".py", ".json", ".jsonl"):
                content = path.read_bytes().replace(b"\r\n", b"\n")
                path.write_bytes(content.replace(b"\n", b"\r\n"))

    after = build_manifest(SNAPSHOT, **places)

    assert after == before
    assert manifest_hash(after) == manifest_hash(before)


def test_the_hash_of_a_manifest_is_that_of_its_plain_json() -> None:
    manifest = {"version": 1, "snapshot": {"b": 0.5, "a": "ω"}, "data": {"x/y": "00"}}
    text = '{"data":{"x/y":"00"},"snapshot":{"a":"ω","b":0.5},"version":1}'

    assert manifest_hash(manifest) == hashlib.sha256(text.encode()).hexdigest()


def test_only_a_committed_manifest_counts(world: World) -> None:
    world.manifest.parent.mkdir(parents=True)
    world.manifest.write_bytes(b"{}\n")
    assert not is_committed(world.manifest)  # no repository

    world.git("init", "--quiet")
    assert not is_committed(world.manifest)  # not added
    world.git("add", "--all")
    assert not is_committed(world.manifest)  # not committed
    world.commit()
    assert is_committed(world.manifest)

    world.manifest.write_bytes(b'{"version": 2}\n')
    assert not is_committed(world.manifest)  # changed since
    world.git("add", "--all")
    assert not is_committed(world.manifest)
    world.manifest.unlink()
    assert not is_committed(world.manifest)


# The command


@pytest.fixture
def ready(worlds: Callable[..., World]) -> World:
    """Development is done, so its cost and its third baseline are known; nothing is frozen."""
    world = worlds(development=(ONE, Item("two", "short", OPEN)), test=(HIDDEN,))
    with world.writing() as session:
        rows = Rows(session, split="development")
        for item in (ONE, Item("two", "short", OPEN)):
            rows.baseline(item, {LOW: 0.6, OPEN: 0.4})
        rows.run("system1", 0, [(ONE, Flow(s1=LOW))])
        rows.run("system2", 0, [(ONE, Flow(offers=(Offer(LOW),)))])
        rows.run("both", 0, [(ONE, Flow(s1=LOW))])
    return world


GO = ("run", "--split", "test", "--live", "--max-usd", "1")


def assert_refused(world: World, *words: str, maximum: str = "1", **environment: str) -> None:
    """The test split does not start: one line says why, and nothing was asked or saved."""
    before = [world.rows(table) for table in (store.runs, store.attempts)]

    done = world.eval(*GO[:-1], maximum, **environment)

    assert done.code == 1
    assert done.err.startswith("recon: ") and done.err.count("\n") == 1, done.err
    for word in words:
        assert word in done.err, done.err
    assert [world.rows(table) for table in (store.runs, store.attempts)] == before
    assert not [row for row in world.rows(store.audit) if row["action"] == "evaluation.start"]


def test_freeze_writes_the_manifest(ready: World) -> None:
    done = ready.eval("freeze")

    assert done.code == 0, done.err
    text = ready.manifest.read_bytes().decode()
    assert "\r" not in text and text.endswith("\n")
    assert json.loads(text) == build_manifest(SNAPSHOT, data_dir=ready.data)
    assert manifest_hash(json.loads(text)) in done.out
    assert "commit" in done.out


def test_the_frozen_settings_are_complete_for_the_chosen_model(ready: World) -> None:
    """The provider and the case limit belong to the model, whatever the environment says."""
    assert ready.eval("freeze", SYSTEM2__MODEL="mistralai/mistral-5-flash").code == 0

    saved = json.loads(ready.manifest.read_bytes())["snapshot"]["system2"]
    assert (saved["model"], saved["provider"]) == ("mistralai/mistral-5-flash", "mistral/zdr")


def test_the_test_split_needs_an_estimate_from_development(worlds: Callable[..., World]) -> None:
    items = (ONE, Item("two", "short", OPEN))
    world = worlds(development=items, test=(HIDDEN,))
    with world.writing() as session:
        rows = Rows(session, split="development")
        rows.run("system1", 0, [(ONE, Flow(s1=LOW))])
        for item in items:
            rows.baseline(item, {LOW: 0.6, OPEN: 0.4})
    assert world.eval("freeze").code == 0
    world.commit()

    assert_refused(world, "estimate")


def test_the_test_split_needs_a_committed_manifest(ready: World) -> None:
    assert_refused(ready, "manifest")
    assert ready.eval("freeze").code == 0
    assert_refused(ready, "commit")


@pytest.mark.parametrize("part", ["snapshot", "prompts", "sources", "data"])
def test_a_manifest_that_does_not_match_stops_the_test_split(ready: World, part: str) -> None:
    assert ready.eval("freeze").code == 0
    manifest = json.loads(ready.manifest.read_bytes())
    name = {"snapshot": "prompt_version"}.get(part) or sorted(manifest[part])[0]
    manifest[part][name] = "0"
    ready.manifest.write_bytes(json.dumps(manifest).encode())
    ready.commit()

    assert_refused(ready, name)


def test_a_changed_setting_or_data_file_stops_the_test_split(ready: World) -> None:
    assert ready.eval("freeze").code == 0
    ready.commit()

    assert_refused(ready, "check", THRESHOLDS__CHECK="0.55")
    path = ready.data / "cases" / "test.jsonl"
    path.write_bytes(path.read_bytes() + b"\n")
    assert_refused(ready, "cases/test.jsonl")


def test_a_refusal_shows_no_name_that_only_a_damaged_manifest_has(ready: World) -> None:
    assert ready.eval("freeze").code == 0
    manifest = json.loads(ready.manifest.read_bytes())
    manifest["data"] |= {HOME: "0", KEY: "0"}
    ready.manifest.write_bytes(json.dumps(manifest).encode())
    ready.commit()

    assert_refused(ready, "an unknown entry")
    done = ready.eval(*GO)
    for planted in ("Users", "notes.txt", KEY):
        assert planted not in done.out + done.err


def test_the_test_split_needs_room_for_the_calls_that_run_at_once(ready: World) -> None:
    """Three times 10,000, 100,000 and 10,000, and the baseline: 361,000. Ten calls of
    development at 5,000,000."""
    assert ready.eval("freeze").code == 0
    ready.commit()

    assert_refused(ready, "0.050361", maximum="0.05036")


def test_a_damaged_manifest_stops_the_test_split(ready: World) -> None:
    ready.manifest.parent.mkdir(parents=True)
    ready.manifest.write_bytes(b"not JSON\n")
    ready.commit()

    assert_refused(ready, "manifest")


def test_the_test_split_runs_whole_and_on_the_default_model(ready: World) -> None:
    """Part of it would be a look at the answers, and the verdict is about the default model."""
    assert ready.eval("freeze").code == 0
    ready.commit()
    for option in (("--cases", "1"), ("--model", "anthropic/claude-sonnet-5.6")):
        done = ready.eval(*GO, *option)
        assert done.code == 2, done.err
        assert option[0] in done.err


@pytest.mark.parametrize(("kinds", "allowed"), [((LOW, OPEN), True), ((LOW, LOW), False)])
def test_no_freeze_while_the_notes_alone_give_the_answer_away(
    worlds: Callable[..., World], kinds: tuple[Any, Any], allowed: bool
) -> None:
    """Section 9: the third baseline is right in at most half of the development cases."""
    items = [Item(f"n{n}", "short", kind) for n, kind in enumerate(kinds)]
    world = worlds(development=items)
    assert world.eval("freeze").code == 1  # not measured yet
    with world.writing() as session:
        rows = Rows(session, split="development")
        rows.run("system1", 0, [(item, Flow(s1=LOW)) for item in items])
        for item in items:
            rows.baseline(item, {LOW: 0.6, OPEN: 0.4})

    done = world.eval("freeze")

    assert (done.code == 0) is allowed, done
    assert world.manifest.exists() is allowed
    if not allowed:
        assert "baseline" in done.err
