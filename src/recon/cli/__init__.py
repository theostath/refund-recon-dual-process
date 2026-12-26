"""The `recon` command; every module in this package adds its own subcommands."""

import argparse
import sys
from collections.abc import Sequence

from recon.domain import ModuleLoadError, load_modules


def _build_parser() -> argparse.ArgumentParser:
    """Let each command module register its parser."""
    parser = argparse.ArgumentParser(prog="recon", description="Refund reconciliation.")
    subparsers = parser.add_subparsers(dest="command", required=True)
    for module in load_modules(__name__, __path__):
        try:
            register = getattr(module, "register", None)
            if not callable(register):
                raise TypeError("it defines no register function")
            register(subparsers)
        except (Exception, SystemExit) as error:
            raise ModuleLoadError(f"could not load {module.__name__}: {error}") from error
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run one command and give its exit code."""
    try:
        parser = _build_parser()
    except ModuleLoadError as error:
        print(f"recon: {error}", file=sys.stderr)
        return 1
    args = parser.parse_args(argv)
    code: int = args.handler(args)
    return code
