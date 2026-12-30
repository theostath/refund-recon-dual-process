"""Fixtures for the tests of questions about a case. No test here can reach a real service."""

import os
import socket
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

if TYPE_CHECKING:
    from q1_support import World

# pytest's importlib mode puts no folder on the path. The data folders, the worker and the search
# for planted names are those of P2, the fake provider of `test_budget.py` is that of T05, and the
# scripted detector of `test_reduction.py` is that of P1. The commands of `test_evaluation.py` run
# in the evaluations of T15.
_HERE = Path(__file__).parent
for _folder in ("t05_models", "t15_evaluation", "p1_privacy", "p2_pipeline", "q1_questions"):
    sys.path.insert(0, str(_HERE.with_name(_folder)))

SETTINGS_PREFIXES = (
    "TYPESAFE_",
    "OPENROUTER_",
    "LANGFUSE_",
    "THRESHOLDS",
    "LIMITS",
    "SYSTEM1",
    "SYSTEM2",
    "QUESTIONS",
    "BUDGET_USD",
    "MODEL_MODE",
    "PROMPT_VERSION",
    "RECON_",
    "OTEL_",
    "DBOS_",
)

# As in P2: the block lasts until the end of the whole test run.
_THIS_COMPUTER = ("127.0.0.1", "::1", "localhost", None)
_resolve = socket.getaddrinfo


def _only_this_computer(host: Any, *args: Any, **kwargs: Any) -> Any:  # noqa: ANN401 - as given
    """Look up this computer only."""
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
    """Make data folders with accounts; ends every worker started on them."""
    from q1_support import World

    made: list[World] = []

    def make(*cases: str, **settings: Any) -> World:  # noqa: ANN401 - as `Settings` takes them
        made.append(World(tmp_path_factory.mktemp("world"), cases, **settings))
        return made[-1]

    yield make
    for world in made:
        world.close()


@pytest.fixture
def world(tmp_path: Path) -> "Iterator[World]":
    """A data folder of the test's own with a saved run of two cases, without a worker."""
    from q1_support import World

    made = World(tmp_path, ("one", "two"))
    yield made
    made.close()
