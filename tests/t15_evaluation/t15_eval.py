"""`recon` in its own process, with fake providers. The argument is a plan as JSON.

It calls `recon.cli.main` as the real program does. Only the HTTP transport is replaced, so the
evaluation has to do its model calls in this process.
"""

import json
import os
import socket
import sys
import threading
from pathlib import Path
from typing import NoReturn

LOCK = threading.Lock()


def no_network(*_args: object, **_kwargs: object) -> NoReturn:
    """Stand in for everything that could reach a real service."""
    raise AssertionError("the evaluation tried to use the network")


def main() -> None:
    """Print the process ID, then run the command and end with its exit code."""
    print(os.getpid(), flush=True)
    plan = json.loads(sys.argv[1])
    path = Path(plan["folder"]) / "requests.jsonl"

    def log(**values: object) -> None:
        # On Windows, threads that append at once lose lines.
        with LOCK, path.open("a", encoding="utf-8") as file:
            file.write(json.dumps(values) + "\n")

    def opened(event: str, arguments: tuple[object, ...]) -> None:
        if event == "open" and str(arguments[0]).endswith("truth.jsonl"):
            log(what="truth")

    sys.addaudithook(opened)
    socket.getaddrinfo = no_network
    import httpx2
    from t15_fake import FakeProviders

    from recon.cli import main as recon

    fake = FakeProviders(log, plan["trouble"])
    httpx2.HTTPTransport.handle_request = lambda _self, request: fake.handle(request)
    code = recon(plan["arguments"])
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(code)


if __name__ == "__main__":
    main()
