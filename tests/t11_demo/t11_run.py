"""`recon` in its own process, with a terminal, a Ctrl+C or a fault if `T11_PLAN` says so."""

import json
import os
import signal
import sys
import threading
import time
from pathlib import Path
from typing import Any

CTRL_C = "<ctrl-c>"


class FakeTerminal:
    """A terminal on which somebody types these lines and then ends the input."""

    encoding = "ascii"
    errors = "strict"

    def __init__(self, lines: list[str]) -> None:
        self.lines = lines

    def isatty(self) -> bool:
        return True

    def fileno(self) -> int:
        raise OSError("this terminal has no file")

    def readline(self, _size: int = -1) -> str:
        if not self.lines:
            return ""  # the end of the input
        line = self.lines.pop(0)
        if line == CTRL_C:
            raise KeyboardInterrupt
        print(line)  # a terminal shows what is typed, the end of the line included
        return f"{line}\n"


def interrupt_when(log: Path) -> None:
    """Do what Ctrl+C does, once a provider has received a request of System 2."""
    while not log.exists() or '"system2"' not in log.read_text(encoding="utf-8"):
        time.sleep(0.02)
    if sys.platform == "win32":
        signal.raise_signal(signal.SIGINT)
    else:  # to the main thread, so that it also ends a wait, as from a keyboard
        signal.pthread_kill(threading.main_thread().ident, signal.SIGINT)


def sabotage(plan: dict[str, Any]) -> None:
    """Break what the plan names, in the database or in the service."""
    from recon import store
    from recon.service import Service

    build = Service.__init__

    def broken(self: Service, settings: Any, **more: Any) -> None:  # noqa: ANN401
        build(self, settings, **more)
        engine = store.make_engine(settings.app_db_path)
        with store.write_session(engine) as session:
            for statement in plan["sql"]:
                session.connection().exec_driver_sql(statement)
        engine.dispose()

    Service.__init__ = broken
    if plan["disarmed"]:
        Service.arm_crash_point = lambda _self, **_named: None


def main() -> int:
    """Run the command line that follows the script's name."""
    plan = json.loads(os.environ["T11_PLAN"])
    if plan["terminal"] is not None:
        sys.stdin = FakeTerminal(plan["terminal"])
        sys.stdout.isatty = lambda: True
    if plan["interrupt"]:
        log = Path(os.environ["T11_LOG"]) / "requests.jsonl"
        threading.Thread(target=interrupt_when, args=(log,), daemon=True).start()
    if plan["sql"] or plan["disarmed"]:
        sabotage(plan)
    from recon.cli import main as recon

    return recon(sys.argv[1:])


if __name__ == "__main__":
    sys.exit(main())
