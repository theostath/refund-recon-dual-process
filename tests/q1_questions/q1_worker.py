"""P2's worker process with the providers of `q1_fake` and a crash after an answer was saved.

The crash is made here, because the armed crash points belong to a case and a question's call has
none. `record_attempts` runs after an attempt was saved and before DBOS notes the step, so that is
where the process ends, once, if the data folder has the file `crash_after_save`.

The file `stop` asks the worker to stop, as its supervisor does. When its workflows are told, the
file `released` appears, so a provider that waits for it answers a worker that is stopping.
"""

import functools
import json
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).parent.with_name("p2_pipeline")))

CRASH = "crash_after_save"
STOP = "stop"
RELEASED = "released"
RELEASE_SECONDS = 0.5  # `Workflows.stop` tells them at once, and then waits longer than this


def crash_once(folder: Path) -> None:
    """Make the first saved attempt of a question the last thing that this process does."""
    from recon.telemetry import Telemetry

    record = Telemetry.record_attempts

    @functools.wraps(record)
    def record_or_die(*args: Any, **kwargs: Any) -> Any:  # noqa: ANN401 - as given
        """End the process at an attempt of a question; record any other."""
        if kwargs["workflow_id"].startswith("question:") and (folder / CRASH).exists():
            (folder / CRASH).unlink()
            os._exit(9)
        return record(*args, **kwargs)

    Telemetry.record_attempts = record_or_die  # type: ignore[method-assign]


def stop_when_asked(folder: Path) -> None:
    """Give `run_worker` an event that the file `stop` sets."""
    from recon import worker
    from recon.workflows import Workflows

    stop = threading.Event()
    end = Workflows.stop

    def look() -> None:
        """Look for the file until it is there."""
        while not (folder / STOP).exists():
            time.sleep(0.05)
        (folder / STOP).unlink()
        stop.set()

    @functools.wraps(end)
    def tell_and_release(self: Workflows, seconds: float) -> bool:
        """Tell the workflows, and let the provider answer a moment later."""
        threading.Timer(RELEASE_SECONDS, (folder / RELEASED).touch).start()
        return end(self, seconds)

    Workflows.stop = tell_and_release  # type: ignore[method-assign]
    worker.run_worker = functools.partial(worker.run_worker, stop=stop)
    threading.Thread(target=look, daemon=True).start()


if __name__ == "__main__":
    import p2_fake
    import p2_worker
    import q1_fake

    p2_fake.FakeWorld = q1_fake.QuestionWorld  # type: ignore[misc]
    data_folder = Path(json.loads(sys.argv[1])["folder"])
    crash_once(data_folder)
    stop_when_asked(data_folder)
    p2_worker.main()
