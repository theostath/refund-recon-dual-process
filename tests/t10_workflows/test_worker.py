"""One worker at a time, how it stops, what it sends, and the command that runs it."""

import json
import os
import signal
import sys
from collections.abc import Callable
from pathlib import Path

import pytest
from pydantic import SecretStr
from t10_fake import JEV_COST, FakeProviders
from t10_support import World, wait_until
from t10_worker import ALREADY_RUNNING

from recon import store
from recon.facts import compute_facts
from recon.generate import load_served
from recon.models import Call, ModelAccess
from recon.privacy import load_detector, reduce_case
from recon.service import Service
from recon.system1 import assess
from recon.worker import running_worker

pytestmark = pytest.mark.integration

STOP_SECONDS = 15  # it stops within 5 of its own; the rest is for a slow machine


def sent(world: World) -> list[tuple[int, str]]:
    """What the worker asked its sender to do, with the process that did."""
    return [(pid, action) for pid, action in map(json.loads, world.lines("sender.jsonl"))]


def test_one_worker_and_how_it_stops(
    worlds: Callable[..., World], monkeypatch: pytest.MonkeyPatch
) -> None:
    # A worker sends only outside tests and CI, and with keys.
    monkeypatch.delenv("PYTEST_CURRENT_TEST")
    monkeypatch.delenv("CI", raising=False)
    world = worlds("held", langfuse_public_key="pk-test", langfuse_secret_key="sk-test")
    assert running_worker(world.settings) is None
    first = world.start_worker(record_sender=True)
    run_id = world.start("held")
    wait_until(lambda: world.requests("held"), "the call that hangs")
    assert running_worker(world.settings) == first.pid

    # AC-20: the second one gives up before it touches anything of the first.
    second = world.start_worker(record_sender=True)
    assert second.exit_code() == ALREADY_RUNNING, second.text()
    assert running_worker(world.settings) == first.pid
    wait_until(lambda: sent(world).count((first.pid, "send_due")) >= 3, "the third pass")
    assert sent(world)[0] == (first.pid, "recover")
    assert sent(world).count((first.pid, "recover")) == 1
    assert {pid for pid, _ in sent(world)} == {first.pid}

    # Ctrl+C, while a provider does not answer.
    (world.folder / "ctrl-c").touch()
    assert first.exit_code(STOP_SECONDS) == 0, first.text()
    assert "stopped" in first.text()
    assert running_worker(world.settings) is None
    assert world.view(run_id, "held").state == "investigating"

    # The next one takes over. The budget is not in the snapshot, so it applies at once.
    (world.folder / "ctrl-c").unlink()
    (world.folder / "release-held").touch()
    third = world.start_worker(settings=world.changes | {"budget_usd": 0})
    view = world.wait(run_id, "held")
    assert (view.state, view.cause) == ("in_review", "budget")
    assert [(a.purpose, a.status, a.cost_nusd) for a in view.attempts] == [
        ("system1", "started", None)
    ]
    assert view.unknown_costs == 1
    assert world.guardrails(run_id, "held")[-1] == "cost/budget/stopped"

    # A kill leaves the lock file, and nothing holds it.
    third.kill()
    assert running_worker(world.settings) is None
    fourth = world.start_worker()
    wait_until(lambda: running_worker(world.settings) == fourth.pid, "the fourth worker")


def record_first_call(world: World, folder: Path, case_id: str) -> None:
    """Write the recording of System 1's answer about a served case."""
    from t10_cases import SCRIPTS, Script

    case = next(case for case in load_served() if case.id == case_id)
    case = reduce_case(case, load_detector()).case  # as the worker asks about it
    name = case.booking.id.removeprefix("booking-")
    SCRIPTS[name] = Script(choice="insufficient_evidence")
    snapshot = world.settings.snapshot()
    models = ModelAccess(
        world.engine,
        budget=lambda: world.settings.budget_nusd,
        typesafe_api_key=SecretStr("ts-test"),
        recordings=folder,
        record=True,
        transport=FakeProviders(world.folder),
    )
    call = Call(workflow_id="recording", purpose="system1", settings=snapshot)
    assess(models, call, case=case, facts=compute_facts(case))
    models.close()


def test_the_command_runs_the_served_cases_without_keys(
    worlds: Callable[..., World], monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC-2, the replay mode of the demo, and a stop request on both systems."""
    world = worlds()
    exceptions = [case.id for case in load_served() if not compute_facts(case).clear_match]
    chosen = exceptions[0]
    recordings = world.folder / "recordings"
    record_first_call(world, recordings, chosen)

    monkeypatch.setenv("RECON_DATA_DIR", str(world.settings.data_dir))
    monkeypatch.setenv("MODEL_MODE", "replay")
    settings = world.settings.model_copy(update={"model_mode": "replay"})
    service = Service(settings)
    try:
        run_id = service.start_run(actor=world.operator).run_id
        worker = world.start_command("--recordings", str(recordings), "--replay-delay", "120")

        def states() -> dict[str, str]:
            return {row["case_id"]: row["state"] for row in world.rows(store.cases)}

        def all_but_one() -> bool:
            busy = {c for c, state in states().items() if state in ("queued", "investigating")}
            return busy == {chosen} and bool(world.rows(store.attempts, run_id=run_id))

        wait_until(all_but_one, "all cases but the one that is replayed slowly")
        found = states()
        clear = [case_id for case_id in found if case_id not in exceptions]
        assert len(clear) == 40
        assert {found[case_id] for case_id in clear} == {"closed_match"}
        missing = [row for row in world.rows(store.cases) if row["state"] == "in_review"]
        assert len(missing) == len(exceptions) - 1
        assert all("no recording" in row["error"] for row in missing)
        causes = {row["cause"] for row in world.rows(store.review_items)}
        assert causes == {"workflow_error"}
        assert [a["case_id"] for a in world.rows(store.attempts, run_id=run_id)] == [chosen]

        another = world.start_command()
        assert another.exit_code() not in (0, None)
        assert "Traceback" not in another.printed()
        assert another.printed()

        # How a supervisor asks for a stop: it reaches a process that waits for a model.
        if sys.platform == "win32":
            os.kill(worker.process.pid, signal.CTRL_BREAK_EVENT)  # the ID of the group
        else:
            os.kill(worker.pid, signal.SIGTERM)
        assert worker.exit_code(STOP_SECONDS) == 0, worker.text()
        assert "Traceback" not in worker.text()

        world.start_command("--recordings", str(recordings))
        view = service.get_case(
            actor=world.viewer,
            run_id=run_id,
            case_id=chosen,
            until=("in_review",),
            timeout=60,
        )
    finally:
        service.close()
    # System 1 answered from the recording; System 2 has none.
    assert (view.cause, view.unknown_costs) == ("workflow_error", 1)
    assert "not_enough_evidence" in view.reasons
    assert [(a.purpose, a.status, a.cost_nusd) for a in view.attempts] == [
        ("system1", "started", None),
        ("system1", "completed", JEV_COST),
    ]


def test_a_live_run_can_be_recorded_and_replayed(
    worlds: Callable[..., World], tmp_path: Path
) -> None:
    """What the demo needs: the same case ends the same way without any provider."""
    recordings = str(tmp_path / "recordings")
    live = worlds("crash")
    live.start_worker(recordings=recordings, record=True)
    first = live.wait(live.start("crash"), "crash")
    assert (first.state, first.cause) == ("in_review", "approval")

    again = worlds("crash", model_mode="replay")
    again.start_worker(recordings=recordings)
    second = again.wait(again.start("crash"), "crash")
    assert again.requests("crash") == []
    assert (second.state, second.cause, second.reasons, second.proposed_candidate_id) == (
        first.state,
        first.cause,
        first.reasons,
        first.proposed_candidate_id,
    )
    assert [(a.purpose, a.turn, a.cost_nusd) for a in second.attempts] == [
        (a.purpose, a.turn, a.cost_nusd) for a in first.attempts
    ]


@pytest.mark.parametrize(
    ("mode", "arguments"),
    [("live", ["--record"]), ("replay", ["--recordings", "somewhere", "--record"])],
)
def test_recording_needs_a_folder_and_live_models(
    worlds: Callable[..., World],
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    arguments: list[str],
) -> None:
    world = worlds()
    monkeypatch.setenv("RECON_DATA_DIR", str(world.settings.data_dir))
    monkeypatch.setenv("MODEL_MODE", mode)
    worker = world.start_command(*arguments)
    assert worker.exit_code() not in (0, None)
    assert "record" in worker.printed()
    assert "Traceback" not in worker.printed()
