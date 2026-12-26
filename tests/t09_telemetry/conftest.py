"""Fixtures for the T9 telemetry tests. No test here can open a socket."""

import os
import socket
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING, NoReturn

import pytest

if TYPE_CHECKING:
    from sqlalchemy import Engine
    from t09_support import Clock, FakeLangfuse

    from recon.config import Settings
    from recon.outbox import Sender
    from recon.telemetry import Telemetry

# pytest's importlib mode does not put this folder on the path; the tests share t09_support.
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
)


def _no_network(*_args: object, **_kwargs: object) -> NoReturn:
    pytest.fail("a test tried to use the network")


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Hide real settings, use a fresh data folder, and block the network."""
    for name in list(os.environ):
        if name.upper().startswith(SETTINGS_PREFIXES):
            monkeypatch.delenv(name)
    monkeypatch.setenv("RECON_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(socket, "getaddrinfo", _no_network)
    monkeypatch.setattr(socket.socket, "connect", _no_network)


@pytest.fixture
def clock() -> "Clock":
    """A clock that moves only when told to."""
    from t09_support import Clock

    return Clock()


@pytest.fixture
def settings() -> "Settings":
    """Live settings with fake keys and a fresh data folder."""
    from t09_support import make_settings

    return make_settings()


@pytest.fixture
def telemetry(settings: "Settings", clock: "Clock") -> "Iterator[Telemetry]":
    """Telemetry of a live process with keys."""
    from recon.telemetry import start_telemetry

    started = start_telemetry(settings, clock=clock)
    yield started
    started.close()


@pytest.fixture
def app(settings: "Settings") -> "Iterator[Engine]":
    """Engine on a fresh application database."""
    from recon.store import init_db, make_engine

    made = make_engine(settings.app_db_path)
    init_db(made)
    yield made
    made.dispose()


@pytest.fixture
def langfuse() -> "FakeLangfuse":
    """A Langfuse that accepts everything until told otherwise."""
    from t09_support import FakeLangfuse

    return FakeLangfuse()


@pytest.fixture
def sender(telemetry: "Telemetry", langfuse: "FakeLangfuse", clock: "Clock") -> "Iterator[Sender]":
    """The worker's sender."""
    from t09_support import make_sender

    made = make_sender(telemetry, langfuse, clock)
    yield made
    made.close()
