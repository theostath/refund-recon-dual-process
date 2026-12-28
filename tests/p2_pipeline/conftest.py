"""Fixtures for the P2 tests. No test here can reach a real service."""

import os
import socket
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

if TYPE_CHECKING:
    from p2_support import World

# pytest's importlib mode does not put this folder on the path; the tests share these modules.
sys.path.insert(0, str(Path(__file__).parent))

SETTINGS_PREFIXES = (
    "TYPESAFE_",
    "OPENROUTER_",
    "LANGFUSE_",
    "THRESHOLDS",
    "LIMITS",
    "SYSTEM1",
    "SYSTEM2",
    "BUDGET_USD",
    "MODEL_MODE",
    "PROMPT_VERSION",
    "RECON_",
    "OTEL_",
    "DBOS_",
)


# The block lasts until the end of the whole test run, and later folders use this computer's own
# sockets. So only the outside world is out of reach.
_THIS_COMPUTER = ("127.0.0.1", "::1", "localhost", None)
_resolve = socket.getaddrinfo


def _only_this_computer(host: Any, *args: Any, **kwargs: Any) -> Any:  # noqa: ANN401 - as given
    if host not in _THIS_COMPUTER:
        raise AssertionError("a test tried to use the network")
    return _resolve(host, *args, **kwargs)


@pytest.fixture(scope="session", autouse=True)
def isolated(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    """Hide real settings from the tests and their processes, and block the network."""
    with pytest.MonkeyPatch.context() as patch:
        for name in list(os.environ):
            if name.upper().startswith(SETTINGS_PREFIXES):
                patch.delenv(name)
        patch.chdir(tmp_path_factory.mktemp("no-env-file"))
        patch.setattr(socket, "getaddrinfo", _only_this_computer)
        yield


@pytest.fixture(scope="session")
def worlds(tmp_path_factory: pytest.TempPathFactory) -> "Iterator[Callable[..., World]]":
    """Make data folders with accounts; ends every worker started on them."""
    from p2_support import World

    made: list[World] = []

    def make(*cases: str) -> World:
        made.append(World(tmp_path_factory.mktemp("world"), cases))
        return made[-1]

    yield make
    for world in made:
        world.close()


@pytest.fixture
def world(tmp_path: Path) -> "Iterator[World]":
    """A data folder of the test's own, without a worker."""
    from p2_support import World

    made = World(tmp_path, ("one",))
    yield made
    made.close()
