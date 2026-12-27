"""Fixtures for the P4 hallucination tests. No test here can reach a real service."""

import os
import shutil
import socket
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx2
import pytest

if TYPE_CHECKING:
    from p4_judge import Jev
    from t15_world import World

# pytest's importlib mode does not put these folders on the path. The evaluations are those of T15.
_TESTS = Path(__file__).parent.parent
for _folder in ("t15_evaluation", "p4_hallucinations"):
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
    """The usual evaluation: the cases `one`, `two` and `three` in development."""
    from p4_support import item

    return worlds(development=[item(name) for name in ("one", "two", "three")])


@pytest.fixture
def jev(monkeypatch: pytest.MonkeyPatch) -> "Jev":
    """The judge, as a fake provider that keeps every request."""
    from p4_judge import Jev

    fake = Jev()
    monkeypatch.setattr(httpx2.HTTPTransport, "handle_request", lambda _self, r: fake.handle(r))
    return fake


@pytest.fixture(scope="session")
def _judged(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A development evaluation with enough sentences for the whole audit, already judged."""
    from p4_judge import ITEMS, Jev, write_many
    from t15_world import World

    folder = tmp_path_factory.mktemp("judged")
    world = World(folder, development=ITEMS)
    fake = Jev()
    try:
        write_many(world)
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(httpx2.HTTPTransport, "handle_request", lambda _self, r: fake.handle(r))
            done = world.eval("judge", "--live", "--max-usd", "1")
        assert done.code == 0, done
        assert fake.bodies
    finally:
        world.close()
    return folder


@pytest.fixture
def judged(_judged: Path, tmp_path: Path) -> "Iterator[World]":
    """A copy of that evaluation, which a test may change."""
    from p4_judge import ITEMS
    from t15_world import World

    folder = tmp_path / "judged"
    shutil.copytree(_judged, folder)
    world = World(folder, development=ITEMS)
    yield world
    world.close()
