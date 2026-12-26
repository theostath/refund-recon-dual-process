"""Options, their errors, and live models that are played by a fake."""

from collections.abc import Callable

import pytest
from t11_fake import DEMO_SET, STORY
from t11_runs import OTHER_MODEL
from t11_support import KEYS, Finished

from recon import store
from recon.models import SYSTEM2_MODELS

pytestmark = pytest.mark.integration


@pytest.mark.parametrize(
    ("name", "named"),
    [
        ("bad-model", tuple(SYSTEM2_MODELS)),
        ("bad-effort", ("low", "high")),
        (
            "bad-crash",
            (
                "mid_model_call",
                "after_response_before_save",
                "after_save_before_checkpoint",
                "after_ledger_commit_before_checkpoint",
                "all",
            ),
        ),
        ("record-in-replay", ("--record", "--live")),
    ],
)
def test_wrong_use_starts_nothing(
    finished: Callable[[str], Finished], name: str, named: tuple[str, ...]
) -> None:
    run = finished(name)
    assert run.code == 2, run.shown()
    message = run.err.partition("error: ")[2]
    assert [one for one in named if one not in message] == []
    assert run.out == ""
    assert (run.workers, run.demo) == ([], None)


def test_live_without_keys_starts_nothing(finished: Callable[[str], Finished]) -> None:
    run = finished("no-keys")
    assert run.code == 1, run.shown()
    (line,) = run.err.splitlines()
    assert "TYPESAFE_API_KEY" in line
    assert "OPENROUTER_API_KEY" in line
    assert (run.workers, run.demo) == ([], None)


def test_only_a_live_worker_gets_the_keys(finished: Callable[[str], Finished]) -> None:
    replayed, live = finished("check"), finished("recorded")
    assert replayed.worker_keys == [[], []]
    models = [name for name in KEYS if not name.startswith("LANGFUSE")]
    assert live.worker_keys == [models, models]


def test_a_model_without_recordings(finished: Callable[[str], Finished]) -> None:
    run = finished("other-model")
    assert run.code == 1, run.shown()
    (line,) = run.err.splitlines()
    assert OTHER_MODEL in line
    assert "high" in line
    assert "--live" in line
    assert "Approved by: " not in run.out
    assert run.head()["System 2"].startswith(OTHER_MODEL)
    assert "effort high" in run.head()["System 2"]
    (row,) = run.rows(store.runs)
    assert (row["snapshot"]["system2"]["model"], row["snapshot"]["system2"]["effort"]) == (
        OTHER_MODEL,
        "high",
    )


def test_live_records_the_whole_demo_set(finished: Callable[[str], Finished]) -> None:
    run = finished("recorded")
    assert run.code == 0, run.shown()
    assert "live" in run.head()["Mode"]
    assert len(run.cases()) == len(DEMO_SET)
    attempts = run.rows(store.attempts)
    assert {row["mode"] for row in attempts} == {"live"}
    assert len(run.requests) == sum(row["status"] == "completed" for row in attempts)
    for told in run.cases():
        assert "replayed" not in told["Cost"]
        assert "spent" in told["Cost"]


def test_what_was_recorded_is_enough_for_a_replay(finished: Callable[[str], Finished]) -> None:
    run = finished("recorded")
    assert run.code == 0, run.shown()
    root = run.log.parents[1]
    made = {
        path.name: path.read_text(encoding="utf-8") for path in (root / "new-recordings").iterdir()
    }
    # `recordings` was made without the demo, and `--check` passes with it in other tests.
    good = {path.name: path.read_text(encoding="utf-8") for path in (root / "recordings").iterdir()}
    assert made == good
    assert "only-for-t11" not in "".join(made.values())


def test_a_case_without_a_proposal_ends_the_demo(finished: Callable[[str], Finished]) -> None:
    run = finished("no-budget")
    assert run.code == 1, run.shown()
    (line,) = run.err.splitlines()
    assert STORY in line
    assert "budget" in line
    assert run.requests == []
    assert run.rows(store.decisions) == []


@pytest.mark.parametrize("name", ["broken-worker", "dying-worker", "dying-later"])
def test_a_worker_that_fails_is_not_the_kill(
    finished: Callable[[str], Finished], name: str
) -> None:
    run = finished(name)
    assert run.code == 1, run.shown()
    assert len(run.err.splitlines()) == 1
    assert "worker" in run.err.lower()
    assert "Worker killed: " not in run.out
