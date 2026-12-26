"""Path setup and shared data for the T4 data tests."""

import sys
from pathlib import Path

import pytest

# pytest's importlib mode does not put this folder on the path; the tests share t04_support.
sys.path.insert(0, str(Path(__file__).parent))

from t04_support import Item, read_cases, read_items

from recon.facts import RefundCase


@pytest.fixture(scope="session")
def clear() -> list[RefundCase]:
    """The committed clear cases."""
    return read_cases("clear")


@pytest.fixture(scope="session")
def development() -> list[Item]:
    """The committed development exceptions with facts and truth."""
    return read_items("development")


@pytest.fixture(scope="session")
def test_set() -> list[Item]:
    """The committed test exceptions with facts and truth."""
    return read_items("test")


@pytest.fixture(params=["development", "test"])
def split(request: pytest.FixtureRequest) -> str:
    """Each split of exceptions in turn."""
    return str(request.param)


@pytest.fixture
def items(split: str, development: list[Item], test_set: list[Item]) -> list[Item]:
    """The exceptions of the current split."""
    return development if split == "development" else test_set
