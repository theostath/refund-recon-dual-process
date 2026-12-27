"""The worker in its own process, with fake providers and a fake Langfuse.

The first argument is a `WorkerPlan` as JSON. It calls `recon.worker.run_worker` as `recon worker`
does. With the detector `real` it passes none, so the program loads its own; the program from
before the reduction, which has no such argument, runs in the same way.
"""

import dataclasses
import json
import os
import re
import socket
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal, NoReturn

DetectorKind = Literal["real", "scripted", "nobody", "broken"]


@dataclasses.dataclass(frozen=True)
class WorkerPlan:
    """What one worker process is given."""

    folder: str
    settings: dict[str, Any]
    cases: tuple[str, ...]
    detector: DetectorKind = "real"


def no_network(*_args: object, **_kwargs: object) -> NoReturn:
    """Stand in for everything that could reach a real service."""
    raise AssertionError("the worker tried to use the network")


def make_detector(kind: DetectorKind) -> Callable[[str], list[Any]]:
    """A detector without a language model.

    `scripted` finds the planted people, `nobody` finds no one, and `broken` raises an error that
    quotes the text and has another such error as its cause.
    """
    from p2_cases import NAME_WORDS

    from recon.privacy import Token

    people = set(NAME_WORDS.split()) if kind == "scripted" else set()

    def detect(text: str) -> list[Any]:
        if kind == "broken":
            try:
                raise KeyError(text)
            except KeyError as error:
                raise ValueError(f"cannot read {text}") from error
        return [
            Token(
                start=match.start(),
                end=match.end(),
                person=match[0] in people,
                proper=match[0] in people,
                function_word=False,
            )
            for match in re.finditer(r"\w+|[^\w\s]", text)
        ]

    return detect


def main() -> None:
    """Print the process ID, then run the worker until it is killed."""
    print(os.getpid(), flush=True)
    plan = WorkerPlan(**json.loads(sys.argv[1]))
    import httpx2

    socket.getaddrinfo = no_network
    from p2_cases import make_case
    from p2_fake import FakeWorld

    from recon.config import Settings
    from recon.worker import run_worker

    fake = FakeWorld(Path(plan.folder))
    httpx2.HTTPTransport.handle_request = lambda _self, request: fake.handle_request(request)
    own = {} if plan.detector == "real" else {"detector": make_detector(plan.detector)}
    run_worker(
        Settings(**plan.settings),
        cases=[make_case(name) for name in plan.cases],
        transport=fake,
        queue_seconds=0.5,
        send_seconds=0.1,
        retry_seconds=0.05,
        **own,
    )
    os._exit(0)


if __name__ == "__main__":
    main()
