"""A second process for the tests: `hash` prints a request hash, `crash` dies at a crash point."""

import os
import sys
from pathlib import Path

from pydantic import SecretStr
from t05_support import FakeProvider, ask1, ask2, good, make_call, snapshot

from recon import models, store
from recon.domain import Proposal

EXIT_CODE = 9


def print_hash(database: str) -> None:
    """Ask in replay mode without recordings; the error names the hash."""
    engine = store.make_engine(Path(database))
    access = models.ModelAccess(engine, budget=lambda: 0, recordings=Path("nothing-here"))
    call = make_call(settings=snapshot("replay"), run_id=f"run-{os.getpid()}")
    for ask in (lambda: ask1(access, call), lambda: ask2(access, call, output_schema=Proposal)):
        try:
            ask()
        except models.UnknownRequest as error:
            print(error.request_hash)


def crash(database: str, point: str) -> None:
    """Die at the crash point, as a killed worker does: nothing is cleaned up."""

    def hook(reached: models.CrashPoint, _call: models.Call) -> None:
        if reached == point:
            os._exit(EXIT_CODE)

    access = models.ModelAccess(
        store.make_engine(Path(database)),
        budget=lambda: 10**9,
        openrouter_api_key=SecretStr("a-key"),
        transport=FakeProvider([good("openrouter")]).transport,
        crash=hook,
    )
    ask2(access)


if __name__ == "__main__":
    {"hash": print_hash, "crash": crash}[sys.argv[1]](*sys.argv[2:])
