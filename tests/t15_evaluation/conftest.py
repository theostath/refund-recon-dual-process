"""Fixtures for the T15 evaluation tests. No test here can reach a real service."""

import os
import socket
import sys
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, NoReturn

import httpx2
import pytest

if TYPE_CHECKING:
    from t15_cases import Item
    from t15_world import World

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
    raise AssertionError("a test tried to use the network")


@pytest.fixture(scope="session", autouse=True)
def isolated(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    """Hide real settings from the tests and their processes, and block the network."""
    with pytest.MonkeyPatch.context() as patch:
        for name in list(os.environ):
            if name.upper().startswith(SETTINGS_PREFIXES):
                patch.delenv(name)
        patch.chdir(tmp_path_factory.mktemp("no-env-file"))
        patch.setattr(socket, "getaddrinfo", _no_network)
        patch.setattr(httpx2.HTTPTransport, "handle_request", _no_network)
        yield


@pytest.fixture
def worlds(tmp_path: Path) -> "Iterator[Callable[..., World]]":
    """Make evaluations with the given cases, each in a folder of its own."""
    from t15_world import World

    made: list[World] = []

    def make(*, development: "Sequence[Item]" = (), test: "Sequence[Item]" = ()) -> World:
        folder = tmp_path / f"world-{len(made)}"
        folder.mkdir()
        made.append(World(folder, development=development, test=test))
        return made[-1]

    yield make
    for world in made:
        world.close()


@pytest.fixture
def world(worlds: "Callable[..., World]") -> "World":
    """An evaluation without cases, for tests that write their own."""
    return worlds()
