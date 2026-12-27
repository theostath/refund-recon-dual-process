"""D-9: the demo's terminal has the names, and the models never get them."""

import json
from pathlib import Path

import pytest
from p2_support import command, requests_in

pytestmark = pytest.mark.integration


def test_the_terminal_has_the_names_and_the_models_do_not(tmp_path: Path) -> None:
    """The story of the demo has two people. The fake System 2 repeats the notes it was sent."""
    done = command(tmp_path, "demo", "--live")

    assert done.code == 0, done.err
    (line,) = [line for line in done.out.splitlines() if line.lstrip().startswith("Explanation:")]
    assert "Kirsten Aldous" in done.out
    assert "PERSON_1" not in line
    requests = json.dumps(requests_in(tmp_path)).casefold()
    assert "person_1" in requests
    for word in ("kirsten", "aldous", "juno"):
        assert word not in requests
    assert "aldous" not in done.err.casefold()
