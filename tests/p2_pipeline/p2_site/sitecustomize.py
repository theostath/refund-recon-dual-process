"""Loaded by every Python process of a command that the tests start, as this folder is on its path.

All HTTP goes to the fake providers. With `P2_BROKEN_MODEL`, the language model cannot be loaded.
"""

import os
import socket
import sys
from pathlib import Path
from typing import NoReturn


def _no_network(*_args: object, **_kwargs: object) -> NoReturn:
    raise AssertionError("a test run tried to use the network")


def _no_model(*_args: object, **_kwargs: object) -> NoReturn:
    raise OSError("MODEL-MARKER is not a package")


socket.getaddrinfo = _no_network
sys.path.insert(0, str(Path(__file__).parents[1]))

import httpx2  # noqa: E402
from p2_fake import FakeWorld  # noqa: E402

_fake = FakeWorld(Path(os.environ["P2_FOLDER"]))
httpx2.HTTPTransport.handle_request = lambda _self, request: _fake.handle_request(request)
if os.environ.get("P2_BROKEN_MODEL"):
    import spacy

    spacy.load = _no_model
