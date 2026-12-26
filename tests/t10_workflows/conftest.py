"""Fixtures for the T10 workflow tests. No test here can reach a real service."""

import os
import socket
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import TYPE_CHECKING, NoReturn

import pytest

if TYPE_CHECKING:
    from t10_support import World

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


def _no_network(*_args: object, **_kwargs: object) -> NoReturn:
    pytest.fail("a test tried to use the network")


@pytest.fixture(scope="session", autouse=True)
def isolated(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    """Hide real settings from the tests and their workers, and block the network."""
    with pytest.MonkeyPatch.context() as patch:
        for name in list(os.environ):
            if name.upper().startswith(SETTINGS_PREFIXES):
                patch.delenv(name)
        patch.chdir(tmp_path_factory.mktemp("no-env-file"))
        patch.setattr(socket, "getaddrinfo", _no_network)
        yield


@pytest.fixture(scope="module")
def worlds(tmp_path_factory: pytest.TempPathFactory) -> "Iterator[Callable[..., World]]":
    """Make data folders with accounts and a service; ends every worker started on them."""
    from t10_support import World

    made: list[World] = []

    def make(*cases: str, **changes: object) -> World:
        made.append(World(tmp_path_factory.mktemp("world"), cases, changes))
        return made[-1]

    yield make
    for world in made:
        world.close()


@pytest.fixture
def world(tmp_path: Path) -> "Iterator[World]":
    """A data folder of the test's own, with the cases that need no worker."""
    from t10_support import World

    made = World(tmp_path, ("clear", "high", "one", "two", "three", "four", "five"), {})
    yield made
    made.close()
