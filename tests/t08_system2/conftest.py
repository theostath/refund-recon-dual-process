"""Path setup for the T8 System 2 and check tests."""

import sys
from pathlib import Path

# pytest's importlib mode does not put this folder on the path; the tests share t08_ modules.
sys.path.insert(0, str(Path(__file__).parent))
