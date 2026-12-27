"""D-8 and AC-P4: a detector that fails, and a language model that is missing."""

import inspect
from collections.abc import Callable
from pathlib import Path

import pytest
from p2_support import World, command, wait_until

from recon import store
from recon.domain import case_workflow_id

TEXT = "the detector of personal data failed"  # that of `DetectorFailed`
CASES = ("one", "two", "both", "clear")


@pytest.fixture(scope="module")
def failed(worlds: Callable[..., World]) -> tuple[World, dict[str, str]]:
    """A worker whose detector raises an error that quotes the text it was given."""
    world = worlds(*CASES)
    runs = {
        "one": world.evaluate("one", arm="system1"),
        "two": world.evaluate("two", arm="system2"),
        "both": world.start("both"),
        "clear": world.start("clear"),
    }
    world.start_worker("broken")
    for name, run_id in runs.items():
        world.wait(run_id, name)
    wait_until(lambda: all("pending" not in world.outbox(r) for r in runs.values()), "the spans")
    return world, runs


@pytest.mark.integration
@pytest.mark.parametrize("name", CASES)
def test_a_person_gets_the_case_and_no_model_does(
    failed: tuple[World, dict[str, str]], name: str
) -> None:
    world, runs = failed
    row = world.case(runs[name], name)
    (item,) = world.rows(store.review_items, run_id=runs[name])

    assert row["state"] == "in_review"
    assert item["cause"] == "workflow_error"
    assert item["proposed_candidate_id"] is None
    assert row["error"] == f"DetectorFailed: {TEXT}"
    workflow_id = case_workflow_id(runs[name], f"case-{name}")
    assert world.rows(store.attempts, workflow_id=workflow_id) == []


@pytest.mark.integration
def test_no_text_is_anywhere(failed: tuple[World, dict[str, str]]) -> None:
    world, _runs = failed

    assert world.requests() == []
    assert world.rows("reductions") == []
    assert world.sent(), "nothing went to Langfuse, so it was not tested"
    assert world.leaks() == {}


@pytest.mark.integration
def test_the_worker_refuses_to_start_without_the_model(tmp_path: Path) -> None:
    """Before its lock, so the supervisor never takes it for a worker that started."""
    done = command(tmp_path, "worker", broken_model=True)

    assert (done.code, done.err.strip().splitlines()[-1]) == (1, f"recon: {TEXT}")
    assert "MODEL-MARKER" not in done.out + done.err
    assert "Traceback" not in done.err
    assert list((tmp_path / "var").rglob("*")) == []


def test_a_worker_takes_a_detector_and_loads_its_own_without_one() -> None:
    from recon.worker import run_worker

    parameter = inspect.signature(run_worker).parameters["detector"]

    assert parameter.kind is inspect.Parameter.KEYWORD_ONLY
    assert parameter.default is None
