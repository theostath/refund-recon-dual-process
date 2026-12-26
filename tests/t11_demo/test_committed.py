"""AC-16: a fresh clone completes the demo set, with the committed recordings of real models.

RED UNTIL RECORDED. `recon demo --live --record` has to run once, with keys, after the
demo is accepted. No code can turn this file green, and nobody should make recordings up for it.
"""

from collections.abc import Callable

import pytest
from t11_fake import STORY
from t11_support import Finished

pytestmark = pytest.mark.integration
HINT = "\nRed until somebody with keys has run: recon demo --live --record\n"


def test_the_committed_recordings_pass_the_check(finished: Callable[[str], Finished]) -> None:
    run = finished("committed")
    assert run.code == 0, HINT + run.shown()
    assert run.out.rstrip().splitlines()[-1] == "Result: passed"
    assert run.network == []


def test_the_story_of_the_real_models_ends_with_one_entry(
    finished: Callable[[str], Finished],
) -> None:
    run = finished("committed")
    assert run.code == 0, HINT + run.shown()
    before = len(run.out.split("Case: ", 1)[0].splitlines())
    told = run.cases()[0]
    assert STORY in told["Case"]
    assert told.number("Ledger") == 1
    assert max(one.height for one in run.cases()) + before <= 40
