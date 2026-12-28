"""A worker with fake providers and a fake detector, started instead of `recon worker`.

Arguments: a folder for its log, and the names of its cases. Settings come from the environment, as
those of the real one do.
"""

import os
import socket
import sys
import time
from pathlib import Path
from typing import NoReturn

sys.path.insert(0, str(Path(__file__).parent.parent / "t13_mcp"))
sys.path.insert(0, str(Path(__file__).parent))

PROCESS_LOG = "processes"  # a folder with a file for each process


def no_network(*_args: object, **_kwargs: object) -> NoReturn:
    """Stand in for everything that could reach a real service."""
    raise AssertionError("the worker tried to use the network")


def main() -> None:
    """Note the process, and run the worker until it is ended."""
    folder = Path(sys.argv[1])
    log = folder / PROCESS_LOG
    log.mkdir(exist_ok=True)
    (log / f"{time.time_ns()}-{os.getpid()}").touch()

    import httpx2

    socket.getaddrinfo = no_network
    httpx2.HTTPTransport.handle_request = no_network

    import t13_fake
    from t14_cases import EXPLANATION, detect, make_case

    from recon.config import Settings
    from recon.worker import run_worker

    t13_fake.EXPLANATION = EXPLANATION
    run_worker(
        Settings(),
        detector=detect,
        cases=[make_case(name) for name in sys.argv[2:]],
        transport=t13_fake.FakeProviders(folder),
        queue_seconds=0.5,
        retry_seconds=0.05,
    )
    os._exit(0)


if __name__ == "__main__":
    main()
