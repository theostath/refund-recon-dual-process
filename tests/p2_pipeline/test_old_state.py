"""D-23: databases that the program from before the reduction left, and the first new worker.

`old_state/` was written by that program; `p2_build_old_state.py` says how. DBOS alone would go on
with the saved steps, which hold names: see INTERFACE.md for what was seen.
"""

import json
from collections.abc import Iterator
from dataclasses import dataclass
from functools import partial
from pathlib import Path

import pytest
from p2_cases import MAX_CHARS, leaks
from p2_support import World, database_leaks, leaks_in, old_world, wait_until

from recon import store
from recon.config import RunSnapshot
from recon.domain import Decision

pytestmark = pytest.mark.integration

OPEN = ("hold1", "hold2", "queued", "forgotten")
OLD_SPANS = {"review": 3, "clear": 1, "posting": 3, "decided": 3, "hold1": 1, "hold2": 3}


@dataclass
class Old:
    """The old data folder, and the runs in it by case."""

    world: World
    runs: dict[str, str]
    before: dict[str, str | None]


def ended(world: World, run_id: str, name: str) -> bool:
    """Whether a new case's workflow has ended and its spans are sent."""
    return world.workflow(run_id, name) == "SUCCESS" and "pending" not in world.outbox(run_id)


@pytest.fixture(scope="module")
def old(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Old]:
    """Two new workers, one after the other, on the old data; and new cases beside the old ones."""
    world, runs = old_world(tmp_path_factory.mktemp("old"), "edge", "off", "off-test", "off-dev")
    (world.folder / "release").touch()  # a held call would be answered, were it made again
    before = {name: world.workflow(run_id, name) for name, run_id in runs.items()}
    unreduced = world.settings.snapshot().model_copy(update={"reduce_personal_data": False})
    runs["edge"] = world.start("edge")
    runs["off"] = world.save_start("off", unreduced)
    runs["off-test"] = world.save_start("off-test", unreduced, split="test")
    runs["off-dev"] = world.save_start("off-dev", unreduced, split="development")
    try:
        for _ in range(2):
            worker = world.start_worker("scripted")
            for name, run_id in runs.items():
                world.wait(run_id, name)
            for name in ("edge", "off-dev"):
                wait_until(partial(ended, world, runs[name], name), f"the end of {name}")
            worker.kill()
        yield Old(world, runs, before)
    finally:
        world.close()


def test_the_old_state_is_what_these_tests_need(tmp_path: Path) -> None:
    """Every kind of work is under way in it, and names are in the saved steps and the spans."""
    world, runs = old_world(tmp_path)
    try:
        assert {name: world.case(run_id, name)["state"] for name, run_id in runs.items()} == {
            "review": "in_review",
            "clear": "closed_match",
            "posting": "posted",
            "decided": "decision_queued",
            "hold1": "investigating",
            "hold2": "investigating",
            "queued": "queued",
            "forgotten": "queued",
        }
        assert {name: world.outbox(run_id) for name, run_id in runs.items()} == {
            name: ["sending" if name in ("review", "clear") else "pending"] * OLD_SPANS.get(name, 0)
            for name in runs
        }
        assert world.workflow(runs["queued"], "queued") == "ENQUEUED"
        assert world.workflow(runs["hold2"], "hold2") == "PENDING"
        assert world.workflow(runs["forgotten"], "forgotten") is None
        assert "operation_outputs.output" in database_leaks(world.settings.dbos_db_path)
        assert "datasource_outputs.output" in database_leaks(world.settings.app_db_path)
        assert "spans.body" in database_leaks(world.settings.telemetry_db_path)
        for row in world.rows(store.runs):
            assert "reduce_personal_data" not in row["snapshot"]
            assert RunSnapshot.model_validate(row["snapshot"]).reduce_personal_data is False
    finally:
        world.close()


def test_no_model_is_asked_about_an_old_case(old: Old) -> None:
    asked = {request["case"] for request in old.world.requests()}

    assert asked == {"edge", "off-dev", ""}
    for request in old.world.requests("edge"):
        assert leaks_in(json.dumps(request["body"])) == []


@pytest.mark.parametrize("name", [*OPEN, "off", "off-test"])
def test_a_person_gets_every_open_old_case(old: Old, name: str) -> None:
    row = old.world.case(old.runs[name], name)
    (item,) = old.world.rows(store.review_items, run_id=old.runs[name])

    assert row["state"] == "in_review"
    assert (item["cause"], item["status"]) == ("workflow_error", "open")
    assert item["proposed_candidate_id"] is None
    assert row["error"].strip()
    assert leaks(row["error"]) == []


@pytest.mark.parametrize("name", ["hold1", "hold2", "queued"])
def test_its_workflow_is_cancelled(old: Old, name: str) -> None:
    assert old.before[name] in ("PENDING", "ENQUEUED")
    assert old.world.workflow(old.runs[name], name) == "CANCELLED"


def test_a_case_that_waited_for_a_person_waits_as_before(old: Old) -> None:
    row = old.world.case(old.runs["review"], "review")
    (item,) = old.world.rows(store.review_items, run_id=old.runs["review"])

    assert (row["state"], row["error"]) == ("in_review", None)
    assert (item["cause"], item["status"]) == ("approval", "open")
    # It was never reduced, so the console has nothing to put back.
    answer = old.world.get(f"/api/runs/{old.runs['review']}/cases/case-review")
    assert "Jonas Halvorsen" in answer.json()["proposal"]["explanation"]


@pytest.mark.parametrize("name", ["posting", "decided"])
def test_decisions_of_people_go_on_and_are_posted_once(old: Old, name: str) -> None:
    assert old.world.case(old.runs[name], name)["state"] == "posted"
    assert len(old.world.rows(store.ledger, case_id=f"case-{name}")) == 1
    (item,) = old.world.rows(store.review_items, run_id=old.runs[name])
    (decision,) = old.world.rows(store.decisions, review_item_id=item["id"])
    assert decision["status"] == "done"


def test_an_unsent_span_of_an_old_run_is_never_sent(old: Old) -> None:
    for name, count in OLD_SPANS.items():
        states = old.world.outbox(old.runs[name])
        assert states[:count] == ["failed"] * count, name
    assert old.world.sent(), "nothing went to Langfuse, so it was not tested"
    for body in old.world.sent():
        # Only the evaluation that asked for it has names in its spans.
        assert leaks_in(body) == [] or b"case-off-dev" in body


def test_new_cases_go_on(old: Old) -> None:
    """The notes of `edge` have just the allowed length, and its placeholders make them longer."""
    row = old.world.case(old.runs["edge"], "edge")
    (reduced,) = old.world.rows("reductions", run_id=old.runs["edge"])

    (item,) = old.world.rows(store.review_items, run_id=old.runs["edge"])

    assert old.world.settings.limits.max_note_chars == MAX_CHARS
    assert sum(len(note["text"]) for note in reduced["reduced_case"]["notes"]) > MAX_CHARS
    assert item["cause"] == "approval"
    assert (row["state"], row["error"]) == ("in_review", None)
    assert old.world.workflow(old.runs["edge"], "edge") == "SUCCESS"


def test_a_development_evaluation_without_the_reduction_goes_on(old: Old) -> None:
    """Its snapshot says false, which is not the same as saying nothing (D-11 against D-23)."""
    row = old.world.case(old.runs["off-dev"], "off-dev")

    assert (row["state"], row["error"]) == ("in_review", None)
    assert old.world.workflow(old.runs["off-dev"], "off-dev") == "SUCCESS"
    assert leaks_in(json.dumps(old.world.requests("off-dev", "system1")[0]["body"]))


def test_a_person_can_close_an_old_case(old: Old) -> None:
    (item,) = old.world.rows(store.review_items, run_id=old.runs["queued"])

    old.world.service.decide(
        actor=old.world.people["senior"],
        review_item_id=item["id"],
        decision=Decision(kind="reject"),
    )

    assert old.world.case(old.runs["queued"], "queued")["state"] == "decision_queued"
