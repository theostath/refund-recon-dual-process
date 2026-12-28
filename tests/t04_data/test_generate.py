"""AC-1: the same bytes every time and everywhere, and loaders that keep the truth apart."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError
from t04_support import ALL_FILES, CASE_FILES, DATA, read_cases, read_json, read_truth

from recon import generate

DIGEST = """
import hashlib
from recon.generate import build_files
files = build_files()
print(hashlib.sha256(repr(sorted(files.items())).encode()).hexdigest())
"""


@pytest.fixture(scope="module")
def built() -> dict[str, bytes]:
    """The files as generated now."""
    return generate.build_files()


@pytest.fixture
def copy(tmp_path: Path) -> Path:
    """A copy of the committed data that a test may damage."""
    return Path(shutil.copytree(DATA, tmp_path / "data"))


def test_generated_bytes_are_the_committed_bytes(built: dict[str, bytes]) -> None:
    assert set(built) == set(ALL_FILES)
    assert [name for name in ALL_FILES if built[name] != (DATA / name).read_bytes()] == []


def test_the_seed_is_recorded_and_used(built: dict[str, bytes]) -> None:
    assert read_json("hashes.json")["seed"] == generate.SEED
    other = generate.build_files(generate.SEED + 1)
    assert json.loads(other["hashes.json"])["seed"] == generate.SEED + 1
    assert [name for name in CASE_FILES if other[name] == built[name]] == []


@pytest.mark.parametrize(
    "changes",
    [
        {"PYTHONHASHSEED": "1", "PYTHONUTF8": "0", "TZ": "Pacific/Auckland"},
        {"PYTHONHASHSEED": "2", "PYTHONUTF8": "1", "TZ": "America/Los_Angeles"},
    ],
)
def test_another_process_generates_the_same_bytes(
    changes: dict[str, str], built: dict[str, bytes], tmp_path: Path
) -> None:
    done = subprocess.run(
        [sys.executable, "-c", DIGEST],
        env=os.environ | changes,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == hashlib.sha256(repr(sorted(built.items())).encode()).hexdigest()
    assert list(tmp_path.iterdir()) == []


def test_write_data_writes_the_same_bytes(built: dict[str, bytes], tmp_path: Path) -> None:
    target = tmp_path / "new" / "data"
    generate.write_data(target)
    found = {p.relative_to(target).as_posix(): p.read_bytes() for p in target.rglob("*.json*")}
    assert found == built


def test_check_data_accepts_the_committed_files() -> None:
    assert generate.check_data() == []
    assert generate.DATA_DIR.resolve() == DATA.resolve()


@pytest.mark.parametrize("name", ALL_FILES)
def test_check_data_names_a_changed_and_a_missing_file(name: str, copy: Path) -> None:
    path = copy / name
    content = path.read_bytes()
    path.write_bytes(content.replace(b"\n", b"\r\n"))
    problems = generate.check_data(copy)
    assert len(problems) == 1
    assert name in problems[0]
    path.unlink()
    problems = generate.check_data(copy)
    assert len(problems) == 1
    assert name in problems[0]


def test_check_data_names_an_unexpected_file(copy: Path) -> None:
    (copy / "cases" / "extra.jsonl").write_text("{}\n", encoding="utf-8")
    problems = generate.check_data(copy)
    assert len(problems) == 1
    assert "cases/extra.jsonl" in problems[0]


def test_loaders_give_each_split() -> None:
    for split in ("clear", "development", "test"):
        assert list(generate.load_cases(split)) == read_cases(split)


def test_load_cases_opens_only_its_own_split(copy: Path) -> None:
    for split in ("clear", "development", "test"):
        for name in ALL_FILES:
            if name != f"cases/{split}.jsonl":
                (copy / name).unlink()
        assert [c.id for c in generate.load_cases(split, copy)] == [c.id for c in read_cases(split)]
        shutil.copytree(DATA, copy, dirs_exist_ok=True)


def test_load_served_needs_neither_the_truth_nor_the_test_set(copy: Path) -> None:
    (copy / "truth.jsonl").unlink()
    (copy / "cases" / "test.jsonl").unlink()
    served = [case.id for case in generate.load_served(copy)]
    assert served == read_json("index.json")["served"]
    assert len(served) == 70


def test_load_truth_gives_every_row() -> None:
    truth = generate.load_truth()
    rows = read_truth()
    assert list(truth) == [row.case_id for row in rows]
    for row in rows:
        found = truth[row.case_id]
        assert json.loads(found.model_dump_json()) == row._asdict()
        with pytest.raises(ValidationError):
            found.type = "refund_too_low"


def test_only_the_evaluator_mentions_the_truth() -> None:
    allowed = {"generate.py", "baselines.py", "evaluate.py", "cli/data.py", "cli/eval.py"}
    package = Path(generate.__file__).parent
    mentions = {
        path.relative_to(package).as_posix()
        for path in package.rglob("*.py")
        if any(word in path.read_text(encoding="utf-8") for word in ("load_truth", "truth.jsonl"))
    }
    assert "generate.py" in mentions
    assert mentions <= allowed
