"""Fixtures for the T5 model access tests. No test here can open a socket."""

import os
import socket
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING, NoReturn

import pytest

if TYPE_CHECKING:
    from sqlalchemy import Engine

# pytest's importlib mode does not put this folder on the path; the tests share t05_support.
sys.path.insert(0, str(Path(__file__).parent))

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
)


def _no_network(*_args: object, **_kwargs: object) -> NoReturn:
    pytest.fail("a test tried to use the network")


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Hide real settings, leave the repository folder, and block the network."""
    for name in list(os.environ):
        if name.upper().startswith(SETTINGS_PREFIXES):
            monkeypatch.delenv(name)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(socket, "getaddrinfo", _no_network)
    monkeypatch.setattr(socket.socket, "connect", _no_network)


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    """Path of an application database that does not exist yet."""
    return tmp_path / "application.sqlite"


@pytest.fixture
def engine(db_path: Path) -> "Iterator[Engine]":
    """Engine on a fresh application database."""
    from recon.store import init_db, make_engine

    made = make_engine(db_path)
    init_db(made)
    yield made
    made.dispose()
