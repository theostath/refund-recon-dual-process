"""Fixtures for the T11 demo tests. Nothing here can reach a real service."""

import os
import socket
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import TYPE_CHECKING, NoReturn

import pytest

if TYPE_CHECKING:
    from t11_support import Finished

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
    """Hide real settings from the tests and their processes, and block the network."""
    with pytest.MonkeyPatch.context() as patch:
        for name in list(os.environ):
            if name.upper().startswith(SETTINGS_PREFIXES):
                patch.delenv(name)
        patch.chdir(tmp_path_factory.mktemp("no-env-file"))
        patch.setattr(socket, "getaddrinfo", _no_network)
        yield


@pytest.fixture(scope="session")
def finished(
    isolated: None,  # noqa: ARG001 - the settings must be hidden first
    tmp_path_factory: pytest.TempPathFactory,
) -> "Iterator[Callable[[str], Finished]]":
    """The finished run of that name. All runs start at the first use, a few at a time."""
    from t11_runs import Runs

    with Runs(tmp_path_factory.mktemp("demo")) as runs:
        yield runs.finished
