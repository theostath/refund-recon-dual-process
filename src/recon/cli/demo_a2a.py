"""`recon demo-a2a`: another agent sends a case, and follows it although the worker is killed."""

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

import sqlalchemy as sa

from recon.cli.demo import _INTERRUPTED, _read_settings

if TYPE_CHECKING:
    from recon.config import Settings
    from recon.facts import RefundCase


def run_demo(
    settings: "Settings",
    *,
    check: bool = False,
    recordings: Path | None = None,
    command: Sequence[str] | None = None,
    cases: "Sequence[RefundCase] | None" = None,
    case_id: str = "case-f3f649a4",
) -> None:
    """Tell the story in a new folder below the data folder.

    `command` is run instead of `recon worker`, and `cases` are served instead of ours. Raises
    `recon.demo.DemoError` if something is not as it should be. No worker is left afterwards.
    """
    from recon.demo_a2a import tell_story  # slow to import, and only needed here

    tell_story(
        settings,
        check=check,
        recordings=recordings,
        command=command,
        cases=cases,
        case_id=case_id,
    )


def _demo(args: argparse.Namespace) -> int:
    """Run the demo, and give its exit code; whatever goes wrong becomes one line."""
    from recon.demo import DemoError
    from recon.demo_report import problem_text

    try:
        # Always a replay, which takes only the data folder from the environment.
        run_demo(_read_settings(live=False), check=args.check, recordings=args.recordings)
    except KeyboardInterrupt:
        print("recon: stopped; no worker is left", file=sys.stderr)
        return _INTERRUPTED
    except DemoError as error:
        print(f"recon: {problem_text(str(error))}", file=sys.stderr)
    except (OSError, sa.exc.SQLAlchemyError) as error:
        print(f"recon: a file could not be used ({type(error).__name__})", file=sys.stderr)
    except Exception as error:
        print(f"recon: the demo could not finish ({type(error).__name__})", file=sys.stderr)
    else:
        return 0
    return 1


def register(subparsers: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    """Add `recon demo-a2a`."""
    parser = subparsers.add_parser(
        "demo-a2a", help="let another agent follow a case over A2A while the worker is killed"
    )
    parser.add_argument(
        "--check", action="store_true", help="also check what the databases hold afterwards"
    )
    parser.add_argument(
        "--recordings", type=Path, metavar="DIR", help="the folder of the saved answers"
    )
    parser.set_defaults(handler=_demo)
