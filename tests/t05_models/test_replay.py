"""Recordings, request hashes, and calls lost in a crash."""

import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from t05_support import (
    MAX_TOKENS,
    MESSAGES,
    OPENROUTER_KEY,
    START,
    SYSTEM1_COST,
    SYSTEM2_COST,
    SYSTEMS,
    TOOL,
    VERDICT,
    Clock,
    FakeProvider,
    System,
    answer_message,
    ask,
    ask1,
    ask2,
    attempts,
    chat_body,
    good,
    good_body,
    make_access,
    make_call,
    ok,
    reserve_for,
    snapshot,
    write_recording,
)

from recon import models
from recon.domain import Proposal

both_systems = pytest.mark.parametrize("system", SYSTEMS)
COSTS = {"typesafe": SYSTEM1_COST, "openrouter": SYSTEM2_COST}
WORKER = Path(__file__).with_name("t05_worker.py")


def replaying(engine: sa.Engine, folder: Path | None, **changes: Any) -> Any:  # noqa: ANN401
    """Access in a clone without keys or money. A request would fail the test."""
    keyless: dict[str, Any] = {
        "typesafe_api_key": None,
        "openrouter_api_key": None,
        "budget": lambda: 0,
        "client_daily_nusd": 0,
        "recordings": folder,
    }
    return make_access(engine, FakeProvider(), **(keyless | changes))


def replay_call(**changes: Any) -> models.Call:  # noqa: ANN401
    settings = snapshot("replay", system2={"case_cost_nusd": 0})
    return make_call(**({"settings": settings, "client_id": "client-1"} | changes))


def hash_of(engine: sa.Engine, system: System = "openrouter") -> str:
    """The hash of the usual request, as the error names it."""
    with pytest.raises(models.UnknownRequest) as caught:
        ask(system, replaying(engine, None), replay_call())
    return caught.value.request_hash


@both_systems
def test_live_responses_are_recorded_and_replayed(
    engine: sa.Engine, tmp_path: Path, system: System
) -> None:
    folder = tmp_path / "recordings"
    live = ask(
        system, make_access(engine, FakeProvider([good(system)]), recordings=folder, record=True)
    )
    (file,) = folder.iterdir()
    assert file.name == f"{live.request_hash}.0.json"

    call = replay_call(workflow_id="case:run-9:case-1", run_id="run-9")
    replayed = ask(system, replaying(engine, folder), call)
    assert replayed.request_hash == live.request_hash
    assert replayed.reused is False
    if system == "typesafe":
        assert (replayed.choices, replayed.yes_no) == (live.choices, live.yes_no)
    else:
        assert (replayed.message, replayed.output) == (live.message, live.output)
    first, second = attempts(engine)
    assert (first["mode"], second["mode"]) == ("live", "replay")
    same = "status served_model served_provider input_tokens output_tokens cost_nusd response"
    assert {name: second[name] for name in same.split()} == {
        name: first[name] for name in same.split()
    }
    assert second["cost_nusd"] == COSTS[system]


def test_nothing_is_recorded_unless_asked(engine: sa.Engine, tmp_path: Path) -> None:
    folder = tmp_path / "recordings"
    ask1(make_access(engine, FakeProvider([good("typesafe")]), recordings=folder))
    assert not folder.exists() or list(folder.iterdir()) == []


def test_a_handwritten_recording_for_each_repeat(engine: sa.Engine, tmp_path: Path) -> None:
    folder = tmp_path / "recordings"
    request_hash = hash_of(engine)
    other = VERDICT.model_copy(update={"candidate_id": "c-fee"})
    bodies = [chat_body(), chat_body(answer_message(other.model_dump_json()))]
    for repeat, body in enumerate(bodies):
        write_recording(folder, request_hash, repeat, "openrouter", body)
    access = replaying(engine, folder)
    assert ask2(access, replay_call()).output == VERDICT
    assert ask2(access, replay_call(workflow_id="w-2", repeat=1)).output == other
    with pytest.raises(models.UnknownRequest) as caught:
        ask2(access, replay_call(workflow_id="w-3", repeat=2))
    assert (caught.value.request_hash, caught.value.repeat) == (request_hash, 2)


def test_an_unknown_request_fails(engine: sa.Engine, tmp_path: Path) -> None:
    folder = tmp_path / "recordings"
    write_recording(folder, hash_of(engine), 0, "openrouter", chat_body())
    with pytest.raises(models.UnknownRequest) as caught:
        ask2(replaying(engine, folder), replay_call(), messages=MESSAGES[:1])
    assert caught.value.retryable is False
    assert caught.value.request_hash in str(caught.value)
    assert attempts(engine) == []


def test_recorded_invalid_output_is_still_invalid(engine: sa.Engine, tmp_path: Path) -> None:
    folder = tmp_path / "recordings"
    write_recording(folder, hash_of(engine), 0, "openrouter", chat_body(finish_reason="length"))
    with pytest.raises(models.InvalidOutput) as caught:
        ask2(replaying(engine, folder), replay_call())
    assert caught.value.reason == "cut_off"


def test_replayed_calls_never_count(engine: sa.Engine, tmp_path: Path) -> None:
    folder = tmp_path / "recordings"
    write_recording(folder, hash_of(engine, "typesafe"), 0, "typesafe", good_body("typesafe"))
    ask1(replaying(engine, folder), replay_call())
    provider = FakeProvider([good("typesafe")])
    body: dict[str, Any] = {}

    def budget() -> int:
        return body.get("reserve", 0)

    access = make_access(engine, provider, budget=budget)
    live = make_call(workflow_id="w-live")
    with pytest.raises(models.LimitExceeded):
        ask1(access, live)
    # Exactly one reserve: the replayed call's cost would not fit beside it.
    ask1(make_access(engine, provider), make_call(workflow_id="w-size"))
    body["reserve"] = reserve_for("typesafe", provider.body()) + SYSTEM1_COST
    provider.replies.append(good("typesafe"))
    ask1(access, live)
    assert [row["mode"] for row in attempts(engine)] == ["replay", "live", "live"]


def test_the_delay_comes_while_the_call_is_open(engine: sa.Engine, tmp_path: Path) -> None:
    folder = tmp_path / "recordings"
    write_recording(folder, hash_of(engine), 0, "openrouter", chat_body())
    seen: list[object] = []

    def sleep(seconds: float) -> None:
        seen.append((seconds, [row["status"] for row in attempts(engine)]))

    def hook(point: str, _call: models.Call) -> None:
        seen.append(point)

    slow = replaying(engine, folder, replay_delay_seconds=2.5, sleep=sleep, crash=hook)
    ask2(slow, replay_call())
    assert seen == ["mid_model_call", (2.5, ["started"]), "after_response_before_save"]
    ask2(slow, replay_call())  # reused: no delay, no crash point
    assert len(seen) == 3


def test_live_calls_have_no_delay(engine: sa.Engine) -> None:
    waits: list[float] = []
    provider = FakeProvider([good("typesafe")])
    ask1(make_access(engine, provider, replay_delay_seconds=2.5, sleep=waits.append))
    assert waits == []


# Request hashes


def test_hashes_leave_out_runs_and_times(engine: sa.Engine) -> None:
    provider = FakeProvider([good("openrouter"), good("openrouter")])
    first = ask2(make_access(engine, provider))
    later = make_access(engine, provider, clock=Clock(START + 86_400))
    call = make_call(
        workflow_id="case:run-2:case-7", run_id="run-2", case_id="case-7", client_id="k", repeat=2
    )
    second = ask2(later, call)
    assert first.request_hash == second.request_hash
    assert re.fullmatch(r"[0-9a-f]{32,}", first.request_hash)
    assert provider.body(0) == provider.body(1)


def test_hashes_depend_on_everything_that_is_sent(engine: sa.Engine) -> None:
    changes: list[tuple[dict[str, Any], dict[str, Any]]] = [
        ({}, {}),
        ({"model": "anthropic/claude-sonnet-5.6"}, {}),
        ({"effort": "high"}, {}),
        ({"max_tokens": MAX_TOKENS + 1}, {}),
        ({}, {"messages": MESSAGES[:1]}),
        ({}, {"tools": [TOOL]}),
        ({}, {"tools": [TOOL], "allow_tools": False}),
        ({}, {"output_schema": Proposal}),
    ]
    found = set()
    for system2, arguments in changes:
        call = make_call(settings=snapshot("replay", system2=system2))
        with pytest.raises(models.UnknownRequest) as caught:
            ask2(replaying(engine, None), call, **arguments)
        found.add(caught.value.request_hash)
    assert len(found) == len(changes)


def start_worker(*arguments: str, hash_seed: str = "0") -> subprocess.CompletedProcess[str]:
    """Run t05_worker in a new process."""
    return subprocess.run(
        [sys.executable, str(WORKER), *arguments],
        env=os.environ | {"PYTHONHASHSEED": hash_seed},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


@pytest.mark.integration
def test_hashes_are_the_same_in_every_process(engine: sa.Engine, db_path: Path) -> None:
    here = [hash_of(engine, "typesafe")]
    with pytest.raises(models.UnknownRequest) as caught:
        ask2(replaying(engine, None), replay_call(), output_schema=Proposal)
    here.append(caught.value.request_hash)
    for seed in ("1", "2"):
        done = start_worker("hash", str(db_path), hash_seed=seed)
        assert done.returncode == 0, done.stderr
        assert done.stdout.split() == here


# Crash points


class Killed(BaseException):
    """Stands for a killed process: no `except Exception` can handle it."""


def killer(point: str) -> Any:  # noqa: ANN401
    """A crash hook that works once, at one point."""
    armed = [point]

    def hook(reached: str, _call: models.Call) -> None:
        if reached in armed:
            armed.clear()
            raise Killed

    return hook


points = pytest.mark.parametrize(
    ("point", "requests"), [("mid_model_call", 1), ("after_response_before_save", 2)]
)


@both_systems
@points
def test_a_lost_call_keeps_its_reserve(
    engine: sa.Engine, system: System, point: str, requests: int
) -> None:
    """The crash table: two attempts, one with unknown cost and one paid."""
    provider = FakeProvider([good(system) for _ in range(requests)])
    access = make_access(engine, provider, crash=killer(point))
    with pytest.raises(Killed):
        ask(system, access)
    (lost,) = attempts(engine)
    assert (lost["status"], lost["cost_nusd"], lost["response"]) == ("started", None, None)
    assert lost["finished_at"] is None

    answer = ask(system, access)
    assert answer.reused is False
    assert len(provider.requests) == requests
    kept, paid = attempts(engine)
    assert kept == lost
    assert lost["reserve_nusd"] == reserve_for(system, provider.body())
    assert (paid["attempt_number"], paid["status"]) == (2, "completed")
    assert paid["cost_nusd"] == COSTS[system]

    # The lost reserve still counts: beside it and the cost, one more reserve must fit.
    spent = lost["reserve_nusd"] + COSTS[system]
    tight = make_access(engine, provider, budget=lambda: spent + lost["reserve_nusd"] - 1)
    with pytest.raises(models.LimitExceeded):
        ask(system, tight, make_call(turn=1))


def test_crash_hooks_run_in_order_with_the_call(engine: sa.Engine) -> None:
    seen: list[tuple[str, int, models.Call]] = []
    provider = FakeProvider([good("openrouter")])

    def hook(point: str, call: models.Call) -> None:
        seen.append((point, len(provider.requests), call))

    call = make_call()
    ask2(make_access(engine, provider, crash=hook), call)
    assert seen == [("mid_model_call", 0, call), ("after_response_before_save", 1, call)]


@pytest.mark.parametrize("point", ["mid_model_call", "after_response_before_save"])
def test_crash_points_work_in_replay(engine: sa.Engine, tmp_path: Path, point: str) -> None:
    folder = tmp_path / "recordings"
    write_recording(folder, hash_of(engine), 0, "openrouter", chat_body())
    access = replaying(engine, folder, crash=killer(point))
    with pytest.raises(Killed):
        ask2(access, replay_call())
    assert ask2(access, replay_call()).output == VERDICT
    assert [(row["status"], row["cost_nusd"]) for row in attempts(engine)] == [
        ("started", None),
        ("completed", SYSTEM2_COST),
    ]


@pytest.mark.integration
@pytest.mark.parametrize("point", ["mid_model_call", "after_response_before_save"])
def test_a_killed_process_leaves_a_started_attempt(
    engine: sa.Engine, db_path: Path, point: str
) -> None:
    done = start_worker("crash", str(db_path), point)
    assert done.returncode == 9, done.stderr
    (lost,) = attempts(engine)
    assert (lost["status"], lost["cost_nusd"]) == ("started", None)
    assert int(lost["process_id"]) != os.getpid()

    ask2(make_access(engine, FakeProvider([ok(chat_body())])))
    kept, paid = attempts(engine)
    assert kept == lost
    assert kept["request_hash"] == paid["request_hash"]
    assert (paid["attempt_number"], paid["cost_nusd"]) == (2, SYSTEM2_COST)


def test_an_interrupted_call_is_not_marked_failed(engine: sa.Engine) -> None:
    def reply(_request: object) -> Any:  # noqa: ANN401
        raise KeyboardInterrupt

    access = make_access(engine, FakeProvider([reply]))
    with pytest.raises(KeyboardInterrupt):
        ask2(access)
    (row,) = attempts(engine)
    assert (row["status"], row["cost_nusd"]) == ("started", None)
    assert OPENROUTER_KEY not in repr(row)
