"""Path setup and the real language model for the P1 privacy tests."""

import sys
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

# pytest's importlib mode does not put this folder on the path; the tests share p1_support.
sys.path.insert(0, str(Path(__file__).parent))

if TYPE_CHECKING:
    from recon.privacy import Detector


@pytest.fixture(scope="session")
def real_detector() -> "Detector":
    """The detector of production. It takes seconds to load, so it is loaded once."""
    from recon.privacy import load_detector

    return load_detector()
