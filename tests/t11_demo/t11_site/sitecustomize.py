"""Loaded by every Python process of a test run, because this folder is on `PYTHONPATH`.

It notes the process, and keeps it off the network: `T11_PROVIDERS` is `none` or a
mode of the fake ones.
"""

import json
import os
import socket
import sys
from pathlib import Path
from typing import NoReturn

LOG = Path(os.environ["T11_LOG"])
PROVIDERS = os.environ["T11_PROVIDERS"]


def note(name: str, value: object) -> None:
    """Append a line to a log of the test run."""
    with (LOG / name).open("a", encoding="utf-8") as file:
        file.write(json.dumps(value) + "\n")


def no_network(*arguments: object, **_named: object) -> NoReturn:
    """Stand in for every way to a real service."""
    note("network.jsonl", [str(argument) for argument in arguments])
    raise OSError("a test run tried to use the network")


note("processes.jsonl", {"pid": os.getpid(), "argv": sys.orig_argv})
socket.getaddrinfo = no_network
IS_WORKER = "worker" in sys.orig_argv
if IS_WORKER:
    keys = json.loads(os.environ["T11_KEYS"])
    note("worker-keys.jsonl", [name for name in keys if name in os.environ])
if IS_WORKER and os.environ.get("T11_BROKEN_WORKER"):
    os._exit(9)
if IS_WORKER and PROVIDERS != "none":
    sys.path.insert(0, str(Path(__file__).parents[1]))
    import httpx2
    from t11_fake import FakeProviders

    fake = FakeProviders(note, PROVIDERS)
    httpx2.HTTPTransport.handle_request = lambda _self, request: fake.handle_request(request)
