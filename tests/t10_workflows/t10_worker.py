"""The worker in its own process, with fake providers. The argument is a `WorkerPlan` as JSON.

It calls `recon.worker.run_worker` as `recon worker` does, and passes what tests need as arguments.
"""

import dataclasses
import json
import os
import signal
import socket
import sys
import threading
import time
from pathlib import Path
from typing import Any, NoReturn

ALREADY_RUNNING = 3
LOG_LOCK = threading.Lock()


@dataclasses.dataclass(frozen=True)
class WorkerPlan:
    """What one worker process is given."""

    folder: str
    settings: dict[str, Any]
    cases: tuple[str, ...]
    queue_seconds: float = 3600
    later_seconds: float = 0  # the process lives that much later, as after a long gap
    record_sender: bool = False
    recordings: str | None = None
    record: bool = False


def live_later(seconds: float) -> None:
    """Move this process's clocks on. Must run before anything else is imported."""
    for name, step in (
        ("time", seconds),
        ("monotonic", seconds),
        ("perf_counter", seconds),
        ("time_ns", int(seconds * 1e9)),
        ("monotonic_ns", int(seconds * 1e9)),
    ):
        real = getattr(time, name)
        setattr(time, name, lambda real=real, step=step: real() + step)


def no_network(*_args: object, **_kwargs: object) -> NoReturn:
    """Stand in for everything that could reach a real service."""
    raise AssertionError("the worker tried to use the network")


def log(folder: Path, name: str, *values: object) -> None:
    """Append one JSON line to a log. On Windows, threads that append at once lose lines."""
    with LOG_LOCK, (folder / name).open("a", encoding="utf-8") as file:
        file.write(json.dumps(values) + "\n")


def interrupt_on_request(folder: Path) -> None:
    """Do what Ctrl+C does once the file `ctrl-c` appears."""
    while not (folder / "ctrl-c").exists():
        time.sleep(0.02)
    signal.raise_signal(signal.SIGINT)


def main() -> None:
    """Print the process ID, then run the worker until it is stopped."""
    print(os.getpid(), flush=True)
    plan = WorkerPlan(**json.loads(sys.argv[1]))
    if plan.later_seconds:
        live_later(plan.later_seconds)
    folder = Path(plan.folder)
    import httpx2

    socket.getaddrinfo = no_network
    httpx2.HTTPTransport.handle_request = no_network

    from t10_cases import make_case
    from t10_fake import FakeProviders

    from recon import outbox, telemetry
    from recon.config import Settings
    from recon.worker import WorkerRunning, run_worker

    record_score = telemetry.Telemetry.record_score

    def logged_score(self: telemetry.Telemetry, **score: Any) -> str:  # noqa: ANN401
        log(folder, "scores.jsonl", score["trace_id"], score["name"], score["value"])
        return record_score(self, **score)

    telemetry.Telemetry.record_score = logged_score
    if plan.record_sender:
        pid = os.getpid()
        outbox.Sender.recover = lambda _self: log(folder, "sender.jsonl", pid, "recover")
        outbox.Sender.send_due = lambda _self: log(folder, "sender.jsonl", pid, "send_due") or 0

    threading.Thread(target=interrupt_on_request, args=(folder,), daemon=True).start()
    try:
        run_worker(
            Settings(**plan.settings),
            # The real one is tested in P2. Here it would replace the markers that these tests seek.
            detector=lambda _text: [],
            cases=[make_case(name) for name in plan.cases],
            transport=FakeProviders(folder),
            recordings=Path(plan.recordings) if plan.recordings else None,
            record=plan.record,
            queue_seconds=plan.queue_seconds,
            send_seconds=0.1,
            retry_seconds=0.05,
        )
    except WorkerRunning as error:
        print(error, file=sys.stderr, flush=True)
        os._exit(ALREADY_RUNNING)
    print("stopped", flush=True)
    os._exit(0)  # a call that hangs keeps its thread, as documented


if __name__ == "__main__":
    main()
