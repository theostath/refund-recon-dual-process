"""`recon telemetry`: what is stored, the export, and the comparison with Langfuse."""

import argparse
import io
import sys
from collections.abc import Callable
from pathlib import Path

import sqlalchemy as sa

from recon.config import Settings, load_settings
from recon.outbox import CompareError, compare_run, delivery
from recon.telemetry import export_spans, open_store, read_status

_GROUPS = ("doubled", "uncertain", "missing", "cost_differs", "matching")


def _run(action: Callable[[Settings, sa.Engine], int]) -> int:
    """Run one command on the telemetry store, and give its exit code."""
    try:
        settings = load_settings(Path(".env"))
        engine = open_store(settings.telemetry_db_path)
        try:
            return action(settings, engine)
        finally:
            engine.dispose()
    except (CompareError, ValueError) as error:
        print(f"recon: {error}", file=sys.stderr)
    except (OSError, sa.exc.SQLAlchemyError) as error:
        print(f"recon: telemetry could not be used ({type(error).__name__})", file=sys.stderr)
    return 1


def _status(_args: argparse.Namespace) -> int:
    """Show what is stored and whether it is sent."""

    def action(settings: Settings, engine: sa.Engine) -> int:
        found = read_status(engine)
        print(f"delivery: {delivery(settings)}")
        print(f"spans: {found.spans}")
        for kind, states in (("spans", found.span_states), ("scores", found.score_states)):
            for state, count in states.items():
                print(f"{kind} {state}: {count}")
        print(f"failed writes: {found.failed_writes}")
        if found.last_error is not None:
            print(f"last error: {found.last_error}")
        return 0

    return _run(action)


def _export(args: argparse.Namespace) -> int:
    """Write every span as JSON Lines."""
    target: Path | None = args.output

    def action(_settings: Settings, engine: sa.Engine) -> int:
        if target is not None:
            with target.open("w", encoding="utf-8", newline="\n") as out:
                export_spans(engine, out)
            return 0
        # Around the console's own encoding and line endings.
        sys.stdout.flush()
        out = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", newline="\n")
        try:
            export_spans(engine, out)
        finally:
            out.detach()
        return 0

    return _run(action)


def _compare(args: argparse.Namespace) -> int:
    """Say which spans of a run Langfuse does not have as they are."""

    def action(settings: Settings, engine: sa.Engine) -> int:
        public_key, secret_key = settings.langfuse_public_key, settings.langfuse_secret_key
        if public_key is None or secret_key is None:
            raise CompareError("LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY are needed")
        found = compare_run(
            engine,
            run_id=args.run,
            base_url=settings.langfuse_base_url,
            public_key=public_key,
            secret_key=secret_key,
        )
        different = 0
        for group in _GROUPS:
            spans = getattr(found, group)
            print(f"{group}: {len(spans)}")
            if group != "matching":
                different += len(spans)
                for span in spans:
                    print(f"  {group} {span.span_id}")
        return 1 if different else 0

    return _run(action)


def register(subparsers: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    """Add `recon telemetry` and its commands."""
    telemetry = subparsers.add_parser("telemetry", help="inspect and export the stored spans")
    commands = telemetry.add_subparsers(dest="action", required=True)

    status = commands.add_parser("status", help="show what is stored and sent")
    status.set_defaults(handler=_status)

    export = commands.add_parser("export", help="write every span as JSON Lines")
    export.add_argument("--output", type=Path, help="a file instead of standard output")
    export.set_defaults(handler=_export)

    compare = commands.add_parser("compare-langfuse", help="compare a run with Langfuse")
    compare.add_argument("--run", required=True, help="the run's ID")
    compare.set_defaults(handler=_compare)
