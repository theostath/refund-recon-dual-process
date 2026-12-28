"""Runs `recon` in this process, and does what Ctrl+C does once a file appears.

The first argument is that file. Windows cannot send Ctrl+C to one process alone.
"""

import signal
import sys
import threading
import time
from pathlib import Path

from recon.cli import main


def interrupt(path: Path) -> None:
    """Wait for the file, then raise the signal."""
    while not path.exists():
        time.sleep(0.02)
    signal.raise_signal(signal.SIGINT)


if __name__ == "__main__":
    threading.Thread(target=interrupt, args=(Path(sys.argv[1]),), daemon=True).start()
    sys.exit(main(sys.argv[2:]))
