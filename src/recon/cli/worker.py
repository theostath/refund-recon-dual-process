"""`recon worker`: work on cases in the foreground until it is told to stop."""

import argparse
import os
import sys
from pathlib import Path

import sqlalchemy as sa

from recon.config import load_settings


def delay_seconds(text: str) -> float:
    """A delay from the command line."""
    seconds = float(text)
    if not 0 <= seconds < float("inf"):
        raise ValueError(text)
    return seconds


def _worker(args: argparse.Namespace) -> int:
    """Run the worker, and end the process with it."""
    from recon.privacy import DetectorFailed  # slow to import, and only needed here
    from recon.worker import WorkerRunning, run_worker

    try:
        run_worker(
            load_settings(Path(".env")),
            recordings=args.recordings,
            record=args.record,
            replay_delay_seconds=args.replay_delay,
        )
    except (WorkerRunning, DetectorFailed, ValueError) as error:
        print(f"recon: {error}", file=sys.stderr)
        return 1
    except (OSError, sa.exc.SQLAlchemyError) as error:
        print(f"recon: the worker could not run ({type(error).__name__})", file=sys.stderr)
        return 1
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)  # a model call that does not answer would keep the process alive


def register(subparsers: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    """Add `recon worker`."""
    parser = subparsers.add_parser("worker", help="work on cases until stopped")
    parser.add_argument("--recordings", type=Path, help="folder of recorded model answers")
    parser.add_argument(
        "--record", action="store_true", help="also write live answers to the recordings"
    )
    parser.add_argument(
        "--replay-delay",
        type=delay_seconds,
        default=0.0,
        metavar="SECONDS",
        help="how long each recorded answer takes",
    )
    parser.set_defaults(handler=_worker)
