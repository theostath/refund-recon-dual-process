"""Path setup for the T3 facts tests."""

import sys
from pathlib import Path

# pytest's importlib mode does not put this folder on the path; the tests share t03_support.
sys.path.insert(0, str(Path(__file__).parent))
