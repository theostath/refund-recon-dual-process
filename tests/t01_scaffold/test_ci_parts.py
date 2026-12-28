"""CI runs the tests in parts. No folder of tests may be left out of them."""

import re
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def parts() -> list[list[str]]:
    """The folders of each part, as the workflow names them."""
    text = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    return [line.split() for line in re.findall(r"^\s+tests: (tests/.+)$", text, re.MULTILINE)]


def test_every_folder_of_tests_is_in_exactly_one_part() -> None:
    folders = {
        "/".join(file.relative_to(ROOT).parts[:-1][:2])
        for file in (ROOT / "tests").rglob("test_*.py")
    }
    named = Counter(folder for part in parts() for folder in part)
    assert set(named) == folders
    assert set(named.values()) == {1}


def test_the_parts_run_at_the_same_time() -> None:
    assert len(parts()) >= 2
