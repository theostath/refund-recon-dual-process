"""A worker with fake providers, which a supervisor starts instead of `recon worker`.

Arguments: a folder for its log, and the names of its cases. Settings come from the environment, as
those of the real one do.
"""

import os
import socket
import sys
import time
from pathlib import Path
from typing import NoReturn

PROCESS_LOG = "processes"  # a folder with a file for each process, as appending is not atomic


def no_network(*_args: object, **_kwargs: object) -> NoReturn:
    """Stand in for everything that could reach a real service."""
    raise AssertionError("the worker tried to use the network")


def main() -> None:
    """Note the process, and run the worker until it is ended."""
    folder = Path(sys.argv[1])

    own = folder / PROCESS_LOG / f"{time.time_ns()}-{os.getpid()}"
    own.parent.mkdir(exist_ok=True)

    def note(event: str) -> None:
        with own.open("a", encoding="utf-8") as log:
            log.write(f"{event}\n")

    note("started")
    import httpx2

    socket.getaddrinfo = no_network
    httpx2.HTTPTransport.handle_request = no_network

    from t13_cases import make_case
    from t13_fake import FakeProviders

    from recon.config import Settings
    from recon.worker import WorkerRunning, run_worker

    try:
        run_worker(
            Settings(),
            cases=[make_case(name) for name in sys.argv[2:]],
            transport=FakeProviders(folder),
            queue_seconds=0.5,
            retry_seconds=0.05,
        )
    except WorkerRunning:
        note("refused")
        os._exit(1)
    os._exit(0)


if __name__ == "__main__":
    main()
