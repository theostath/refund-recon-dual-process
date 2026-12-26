"""Path setup for the T7 System 1 and router tests."""

import sys
from pathlib import Path

# pytest's importlib mode does not put this folder on the path; the tests share t07_ modules.
sys.path.insert(0, str(Path(__file__).parent))
