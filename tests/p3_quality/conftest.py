"""Fixtures for the P3 latency tests. No test here can reach a real service."""

import os
import socket
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

if TYPE_CHECKING:
    from sqlalchemy import Engine
    from t15_world import World

# pytest's importlib mode does not put these folders on the path. The fake providers are those of
# T5, and the evaluations those of T15.
_TESTS = Path(__file__).parent.parent
for _folder in ("t05_models", "t15_evaluation", "p3_quality"):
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


@pytest.fixture
def engine(tmp_path: Path) -> "Iterator[Engine]":
    """Engine on a fresh application database."""
    from recon.store import init_db, make_engine

    made = make_engine(tmp_path / "application.sqlite")
    init_db(made)
    yield made
    made.dispose()


@pytest.fixture
def worlds(tmp_path: Path) -> "Iterator[Callable[..., World]]":
    """Make evaluations with the given cases, each in a folder of its own."""
    from t15_world import World

    made: list[World] = []

    def make(**cases: object) -> World:
        folder = tmp_path / f"world-{len(made)}"
        folder.mkdir()
        made.append(World(folder, **cases))  # type: ignore[arg-type]
        return made[-1]

    yield make
    for world in made:
        world.close()


@pytest.fixture
def world(worlds: "Callable[..., World]") -> "World":
    """An evaluation without cases."""
    return worlds()
