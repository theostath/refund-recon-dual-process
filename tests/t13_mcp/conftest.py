"""Fixtures for the T13 MCP tests. Nothing here can reach a real service."""

import os
import socket
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

if TYPE_CHECKING:
    from t13_support import World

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
    "FASTAPI_",
    "DBOS_",
)

_look_up = socket.getaddrinfo


def _only_this_machine(host: Any, *arguments: Any, **named: Any) -> Any:  # noqa: ANN401
    """Look up an address, unless it is anywhere else."""
    if host != "127.0.0.1":
        pytest.fail("a test tried to use the network")
    return _look_up(host, *arguments, **named)


@pytest.fixture(scope="session", autouse=True)
def isolated(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    """Hide real settings from the tests and their processes, and block the network."""
    with pytest.MonkeyPatch.context() as patch:
        for name in list(os.environ):
            if name.upper().startswith(SETTINGS_PREFIXES):
                patch.delenv(name)
        patch.chdir(tmp_path_factory.mktemp("no-env-file"))
        patch.setattr(socket, "getaddrinfo", _only_this_machine)
        yield


@pytest.fixture(scope="module")
def worlds(tmp_path_factory: pytest.TempPathFactory) -> "Iterator[Callable[..., World]]":
    """Make data folders with accounts and a console; ends every server and worker on them."""
    from t13_support import World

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
    from t13_support import World

    made = World(tmp_path, ("clear", *(f"n{number}" for number in range(12))))
    yield made
    made.close()


@pytest.fixture(scope="module")
def live(worlds: "Callable[..., World]") -> "World":
    """A console on a real socket, with a real worker whose providers are fake."""
    names = ("clear", "asked", "asked-too", "held", "sure", "also-sure")
    world = worlds(*names, live=True)
    world.start_worker()
    return world
