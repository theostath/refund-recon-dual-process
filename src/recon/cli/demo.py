"""`recon demo`: kill a worker in the middle of a case, and see the case end all the same."""

import argparse
import sys
from collections.abc import Callable
from decimal import Decimal
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

import sqlalchemy as sa
from pydantic import Field, SecretStr, ValidationError
from pydantic_settings import BaseSettings

from recon.config import Settings

if TYPE_CHECKING:
    from recon.demo import Options

_DEFAULT_CRASH_POINT = "mid_model_call"
_INTERRUPTED = 130


class _DataSettings(BaseSettings):
    """The only setting of the person that a replay looks at."""

    model_config = Settings.model_config

    data_dir: Path = Field(default=Path("var"), validation_alias="RECON_DATA_DIR")


class _LiveSettings(_DataSettings):
    """What a live demo takes as well."""

    typesafe_api_key: SecretStr | None = None
    openrouter_api_key: SecretStr | None = None
    langfuse_public_key: SecretStr | None = None
    langfuse_secret_key: SecretStr | None = None
    langfuse_base_url: str | None = None
    budget_usd: Decimal | None = Field(default=None, ge=0)


def _read_settings(*, live: bool) -> Settings:
    """The default settings with the person's data folder, and for live models the keys."""
    from recon.demo import DemoError

    kind: Callable[..., _DataSettings] = _LiveSettings if live else _DataSettings
    try:
        found = kind(_env_file=Path(".env"))
    except UnicodeDecodeError:
        raise DemoError(".env is not valid UTF-8") from None
    except ValidationError as error:
        names = sorted({str(problem["loc"][0]).upper() for problem in error.errors()})
        raise DemoError(f"these settings cannot be used: {', '.join(names)}") from None
    given = {name: getattr(found, name) for name in found.model_fields_set - {"data_dir"}}
    # Built without the environment, whose other values would not fit the recordings.
    settings = Settings.model_construct(
        RECON_DATA_DIR=found.data_dir, model_mode="live" if live else "replay", **given
    )
    keys = {
        "TYPESAFE_API_KEY": settings.typesafe_api_key,
        "OPENROUTER_API_KEY": settings.openrouter_api_key,
    }
    missing = [
        name for name, key in keys.items() if key is None or not key.get_secret_value().strip()
    ]
    if live and missing:
        raise DemoError(f"--live needs {' and '.join(missing)}, in the environment or in .env")
    return settings


def _options(parser: argparse.ArgumentParser, args: argparse.Namespace) -> "Options":
    """The options, or exit code 2 with the values that are allowed."""
    from recon.demo import RECORDINGS, Options
    from recon.demo_report import CRASH_POINTS
    from recon.models import SYSTEM2_MODELS

    def check(name: str, value: str, allowed: tuple[str, ...]) -> None:
        if value not in allowed:
            parser.error(f"argument {name}: {value!a} is not one of {', '.join(allowed)}")

    model = args.model or Settings.model_fields["system2"].default.model
    check("--crash", args.crash, (*CRASH_POINTS, "all"))
    check("--model", model, tuple(SYSTEM2_MODELS))
    check("--effort", args.effort, SYSTEM2_MODELS[model].efforts)
    if args.record and not args.live:
        parser.error("--record needs --live: only answers of real models are worth saving")
    return Options(
        crash_points=CRASH_POINTS if args.crash == "all" else (args.crash,),
        every_case=args.all_cases or args.check or args.record,
        check=args.check,
        record=args.record,
        model=model,
        effort=args.effort,
        recordings=args.recordings or RECORDINGS,
    )


def _demo(parser: argparse.ArgumentParser, args: argparse.Namespace) -> int:
    """Run the demo, and give its exit code."""
    try:
        return _run(parser, args)
    except KeyboardInterrupt:
        print("recon: stopped; no worker is left", file=sys.stderr)
        return _INTERRUPTED


def _run(parser: argparse.ArgumentParser, args: argparse.Namespace) -> int:
    """Run the demo; whatever goes wrong becomes one line."""
    from recon.demo import DemoError, run_demo  # slow to import, and only needed here
    from recon.demo_report import problem_text

    options = _options(parser, args)
    try:
        run_demo(options, _read_settings(live=args.live))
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
    """Add `recon demo`."""
    parser = subparsers.add_parser(
        "demo", help="kill a worker in the middle of a case, and see the case end all the same"
    )
    parser.add_argument(
        "--crash",
        default=_DEFAULT_CRASH_POINT,
        metavar="POINT",
        help="where the worker is killed, or 'all' for every place in turn; default: %(default)s",
    )
    parser.add_argument("--all-cases", action="store_true", help="show four more cases afterwards")
    parser.add_argument(
        "--check", action="store_true", help="show all cases, and check what the databases hold"
    )
    parser.add_argument("--model", metavar="NAME", help="the System 2 model; a wrong one lists all")
    parser.add_argument("--effort", default="low", metavar="LEVEL", help="low or high")
    parser.add_argument(
        "--live", action="store_true", help="ask the real models, which needs keys and costs money"
    )
    parser.add_argument(
        "--record", action="store_true", help="with --live: show all cases, and save the answers"
    )
    parser.add_argument(
        "--recordings", type=Path, metavar="DIR", help="the folder of the saved answers"
    )
    parser.set_defaults(handler=partial(_demo, parser))
