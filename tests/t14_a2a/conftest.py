"""Fixtures for the T14 A2A tests. Nothing here can reach a real service."""

import os
import socket
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

if TYPE_CHECKING:
    from t14_support import World

# pytest's importlib mode does not put these folders on the path. The world, the cases and the fake
# providers are those of T13, whose console these tests extend.
_TESTS = Path(__file__).parent.parent
for _folder in ("t13_mcp", "t14_a2a"):
    sys.path.insert(0, str(_TESTS / _folder))

SETTINGS_PREFIXES = (
    "TYPESAFE_",
    "OPENROUTER_",
    "OPENAI_",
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
    "FASTAPI_",
    "DBOS_",
)

# The block lasts until the end of the whole test run, and other folders use this computer's own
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


@pytest.fixture(scope="module")
def worlds(tmp_path_factory: pytest.TempPathFactory) -> "Iterator[Callable[..., World]]":
    """Make data folders with accounts and a console; ends every server and worker on them."""
    from t14_support import World

    made: list[World] = []

    def make(*cases: str, **options: Any) -> World:  # noqa: ANN401 - the options of `World`
        world = World(tmp_path_factory.mktemp("world"), cases, **options)
        made.append(world)
        return world

    yield make
    for world in reversed(made):
        world.close()


@pytest.fixture(scope="module")
def shared(worlds: "Callable[..., World]") -> "World":
    """One console for the tests of a file that leave nothing open behind."""
    return worlds("one", "two", "clear")


@pytest.fixture
def world(tmp_path: Path) -> "Iterator[World]":
    """A console on a data folder of the test's own."""
    from t14_support import World

    made = World(tmp_path, ("clear", *(f"n{number}" for number in range(12))))
    yield made
    made.close()


@pytest.fixture(scope="module")
def served(worlds: "Callable[..., World]") -> "World":
    """A console on a real socket without a worker: the tests move the cases themselves."""
    return worlds(*(f"s{number}" for number in range(30)), live=True)


@pytest.fixture(scope="module")
def live(worlds: "Callable[..., World]") -> "World":
    """A console on a real socket, with a real worker whose providers are fake."""
    world = worlds("clear", "asked", "asked-too", "held", live=True)
    world.start_worker()
    return world
