"""`recon data`: write the synthetic cases, or check that the files match the generator."""

import argparse
import sys
from pathlib import Path

from recon.generate import DATA_DIR, check_data, write_data


def _data(args: argparse.Namespace) -> int:
    """Write the files, or say which ones differ."""
    folder: Path = args.dir
    try:
        if not args.check:
            write_data(folder)
            return 0
        problems = check_data(folder)
    except OSError as error:
        print(f"recon: the data could not be used ({type(error).__name__})", file=sys.stderr)
        return 1
    for problem in problems:
        print(f"recon: {problem}", file=sys.stderr)
    return 1 if problems else 0


def register(subparsers: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    """Add `recon data`."""
    parser = subparsers.add_parser("data", help="write or check the synthetic cases")
    parser.add_argument("--check", action="store_true", help="compare only, and write nothing")
    parser.add_argument("--dir", type=Path, default=DATA_DIR, help="another data folder")
    parser.set_defaults(handler=_data)
