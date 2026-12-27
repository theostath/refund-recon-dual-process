"""`recon eval`: measure the three arms, tune, freeze and report (section 10 of the contract).

Without `--live` nothing here asks a model, and `run` only says what it would cost.
"""

import argparse
import json
import os
import sys
from collections.abc import Callable
from decimal import Decimal, InvalidOperation
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

import sqlalchemy as sa
from pydantic import ValidationError

from recon.config import RunSnapshot, Settings, load_settings
from recon.generate import DATA_DIR

if TYPE_CHECKING:
    from recon.evaluation_live import Ended, Offer, Request

_ACTIONS = ("run", "estimate", "tune", "freeze", "report", "quality")
_ARMS = ("system1", "system2", "both", "baseline")
_MOST_USD = 1_000_000  # anything above is a slip of the finger


# Options


def _dollars(text: str) -> int:
    """A maximum from the command line, in nano-dollars."""
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise argparse.ArgumentTypeError(f"{text!a} is not an amount in dollars") from None
    if not value.is_finite() or not 0 < value <= _MOST_USD or (nusd := int(value * 10**9)) == 0:
        raise argparse.ArgumentTypeError(f"{text!a} is not an amount over 0")
    return nusd


def _positive(text: str) -> int:
    """A whole number from 1."""
    number = int(text)
    if number < 1:
        raise argparse.ArgumentTypeError(f"{text!a} is less than 1")
    return number


def _arms(text: str) -> tuple[str, ...]:
    """A list of arms, each once and in the usual order."""
    names = {name.strip() for name in text.split(",")}
    if unknown := names - set(_ARMS):
        raise argparse.ArgumentTypeError(
            f"{', '.join(map(ascii, sorted(unknown)))} is not one of {', '.join(_ARMS)}"
        )
    return tuple(arm for arm in _ARMS if arm in names)


def _check_options(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    """Exit with code 2 for options that do not go together or are not offered."""
    from recon.models import SYSTEM2_MODELS

    if args.live and args.action != "run":
        parser.error(f"--live does not go with `{args.action}`, which asks no model")
    if args.live and args.max_usd is None:
        parser.error("--live needs --max-usd, the most that this command may spend")
    if args.action not in ("report", "quality") and (args.json or args.out is not None):
        parser.error("--json and --out go with `report` and `quality` only")
    if args.no_reduction and (args.split == "test" or args.action not in ("run", "estimate")):
        parser.error("--no-reduction is only for running or estimating the development split")
    if args.split == "test":
        for name in ("cases", "model", "effort"):
            if getattr(args, name) is not None:
                parser.error(f"--{name} is for development: the test split runs whole and frozen")
    if args.model is not None and args.model not in SYSTEM2_MODELS:
        parser.error(f"--model: {args.model!a} is not one of {', '.join(SYSTEM2_MODELS)}")
    efforts = {effort for model in SYSTEM2_MODELS.values() for effort in model.efforts}
    if args.effort is not None and args.effort not in efforts:
        parser.error(f"--effort: {args.effort!a} is not one of {', '.join(sorted(efforts))}")


def read_settings() -> Settings:
    """The settings of the environment and `.env`; a problem is told in one line, without values."""
    try:
        return load_settings(Path(".env"))
    except ValidationError as error:
        names = sorted({"__".join(map(str, one["loc"])).upper() for one in error.errors()})
        raise ValueError(f"these settings cannot be used: {', '.join(names)}") from None


def _snapshot(args: argparse.Namespace, settings: Settings) -> RunSnapshot:
    """The settings to measure. The evaluation is always live, whatever a replay is set up for."""
    from recon.evaluation_base import EvaluationError
    from recon.models import InvalidCall, choose_system2

    snapshot = settings.snapshot().model_copy(
        update={"mode": "live", "reduce_personal_data": not args.no_reduction}
    )
    try:
        return choose_system2(snapshot, args.model or snapshot.system2.model, args.effort)
    except InvalidCall as error:
        raise EvaluationError(str(error)) from None


# Commands


def _request(args: argparse.Namespace, settings: Settings) -> "Request":
    """What the options ask for, with the manifest as it would be now."""
    from recon.evaluate import build_manifest, manifest_hash
    from recon.evaluation_live import Request

    snapshot = _snapshot(args, settings)
    manifest = build_manifest(snapshot, data_dir=args.data)
    return Request(
        split=args.split,
        arms=args.arms,
        repeats=args.repeats,
        first_cases=args.cases,
        snapshot=snapshot,
        manifest=manifest,
        manifest_hash=manifest_hash(manifest),
        manifest_file=args.manifest,
        data_dir=args.data,
        max_nusd=args.max_usd if args.live else None,
    )


def _tell_offer(request: "Request", found: "Offer") -> None:
    """Say what is left to do and what it will cost."""
    from recon.evaluation_base import ARM_NAMES, dollars

    system2 = request.snapshot.system2
    print(f"The {request.split} split, with {system2.model} at {system2.effort} effort.")
    counts = [f"{count} of {ARM_NAMES[arm]}" for arm, count in found.left.counts.items()]
    print(f"Left to do, in case-runs: {', '.join(counts) or 'nothing'}.")
    if found.estimate_nusd is None:
        print(
            "There is no estimate: it needs a finished development case-run of each of these "
            "arms, with this model and effort."
        )
    else:
        print(f"Estimate, from the mean costs of development: {dollars(found.estimate_nusd)}.")


def _run(args: argparse.Namespace, settings: Settings) -> int:
    """Say what the evaluation will cost, or with `--live` run what is left of it."""
    from recon.evaluation_base import dollars
    from recon.evaluation_live import approve, offer, run_live

    request = _request(args, settings)
    if not args.live:
        found = offer(request, settings)
        _tell_offer(request, found)
        print(f"The budget leaves {dollars(found.allowance_nusd)} for this split.")
        least = f"{found.least_max_usd} or more" if found.room_nusd is not None else "DOLLARS"
        print(f"Nothing was asked. Real calls cost money; for them, add --live --max-usd {least}.")
        return 0

    approved = approve(request, settings)
    _tell_offer(request, approved)
    print(f"This command spends at most {dollars(approved.allowance_nusd)}.", flush=True)
    if approved.room_nusd is None and {"system2", "both"} & approved.left.counts.keys():
        print(
            "Nobody knows yet what a call of this model reserves. With a small --max-usd, "
            "case-runs can hit it and their calls then cost money twice.",
            flush=True,
        )
    try:
        code = _tell_end(request, run_live(request, settings, say=partial(print, flush=True)))
    except Exception as error:
        code = _explain(error)
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(code)  # a model call that does not answer would keep the process alive


def _tell_end(request: "Request", ended: "Ended") -> int:
    """Say what is still left, and give the exit code."""
    left = ended.left
    if not left.counts:
        print(f"Complete. `recon eval report --split {request.split}` shows the results.")
        return 0
    parts = [f"{left.invalid} invalid", f"{left.not_run} unfinished"]
    if left.baseline:
        parts.append(f"{len(left.baseline)} without the baseline's answer")
    _say(
        f"{'stopped' if ended.interrupted else 'not complete'}: {', '.join(parts)}; "
        "the same command goes on, and finished case-runs are not paid for again, but the calls of "
        "a case-run that hit the budget are, and so are those of one that failed or was cancelled"
    )
    return 1


def _tune(args: argparse.Namespace, settings: Settings) -> int:
    """Print the thresholds to use; nothing is written."""
    from recon import evaluate
    from recon.evaluation_base import EvaluationError, evaluation_settings, reading

    with reading(evaluation_settings(settings).app_db_path) as session:
        if session is None:
            raise EvaluationError("there is no development run to tune with")
        found = evaluate.tune(session, data_dir=args.data)
    print(
        f"# Chosen from {found.case_runs} development case-runs and {found.proposals} first "
        "proposals. Put these in the environment or in .env:"
    )
    for name, value in found.thresholds.model_dump().items():
        print(f"THRESHOLDS__{name.upper()}={value}")
    if not found.check_found:
        print("# No value of the check keeps false alarms to 10%, so that one is as it was.")
    return 0


def _freeze(args: argparse.Namespace, settings: Settings) -> int:
    """Write the manifest that the test split needs."""
    from recon import evaluate
    from recon.evaluation_base import (
        EvaluationError,
        evaluation_settings,
        newest_evaluation,
        reading,
    )

    snapshot = _snapshot(args, settings)
    score: tuple[int, int] | None = None
    with reading(evaluation_settings(settings).app_db_path) as session:
        newest = None
        if session is not None:
            newest = newest_evaluation(session, "development", only_reduced=True)
        if session is not None and newest is not None:
            score = evaluate.notes_only_score(session, manifest_hash=newest, data_dir=args.data)
    if score is None:
        raise EvaluationError(
            "the baseline with the notes alone has not been measured on every case of the newest "
            "development evaluation"
        )
    right, asked = score
    if 2 * right > asked:
        raise EvaluationError(
            f"the baseline with the notes alone is right in {right} of {asked} development "
            "cases, and more than half means that the notes give the answers away"
        )
    manifest = evaluate.build_manifest(snapshot, data_dir=args.data)
    target: Path = args.manifest
    target.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(manifest, indent=2, ensure_ascii=False) + "\n"
    target.write_bytes(text.encode())
    print(f"Manifest {evaluate.manifest_hash(manifest)} is written.")
    print("Now commit it. The test split runs only while nothing in it has changed.")
    return 0


def _compare_data(args: argparse.Namespace, manifest_hash: str) -> bool:
    """Whether the data could be compared with that of the evaluation; refuse if it differs."""
    from recon import evaluate
    from recon.evaluation_base import (
        EvaluationError,
        data_hashes,
        differences_text,
        read_manifest,
    )

    saved = read_manifest(args.manifest)
    if saved is None or evaluate.manifest_hash(saved) != manifest_hash:
        return False
    now = {"data": data_hashes(args.data)}
    if found := evaluate.manifest_differences({"data": saved["data"]}, now):
        raise EvaluationError(f"the data is not what was measured: {differences_text(found)}")
    return True


def _report(args: argparse.Namespace, settings: Settings) -> int:
    """Show the newest evaluation of the split, or write it to a file."""
    from recon import evaluate
    from recon.evaluation_base import (
        EvaluationError,
        evaluation_settings,
        newest_evaluation,
        reading,
    )

    with reading(evaluation_settings(settings).app_db_path) as session:
        newest = None if session is None else newest_evaluation(session, args.split)
        if session is None or newest is None:
            raise EvaluationError(f"there is no evaluation of the {args.split} split yet")
        # Development has nothing to compare with.
        compared = _compare_data(args, newest) if args.split == "test" else None
        found = evaluate.build_report(
            session, split=args.split, manifest_hash=newest, data_dir=args.data
        )
        found["data_compared"] = compared
    if compared is False:
        _say("no manifest of this evaluation is there, so the data could not be compared with it")
    return _show(args, found, evaluate.to_markdown)


def _quality(args: argparse.Namespace, settings: Settings) -> int:
    """Show how long calls and cases took, in every evaluation, or write it to a file."""
    from recon.evaluation_base import EvaluationError, evaluation_settings, reading
    from recon.evaluation_quality import build_quality, to_markdown

    with reading(evaluation_settings(settings).app_db_path) as session:
        if session is None:
            raise EvaluationError("there is no evaluation yet")
        found = build_quality(session)
    return _show(args, found, to_markdown)


def _show(
    args: argparse.Namespace, found: dict[str, Any], to_text: Callable[[dict[str, Any]], str]
) -> int:
    """Print a report as text or as JSON, or write it to a file."""
    text = json.dumps(found, indent=2) + "\n" if args.json else to_text(found)
    if args.out is None:
        print(text, end="")
        return 0
    target: Path = args.out
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(text.encode())
    print("The report is written.")
    return 0


def _say(text: str) -> None:
    """One line for the person that is not a result."""
    print(f"recon: {text}", file=sys.stderr, flush=True)


def _explain(error: Exception) -> int:
    """Say in one line what went wrong, without a value or a path, and give the exit code."""
    from recon.evaluation_base import EvaluationError
    from recon.privacy import DetectorFailed

    if isinstance(error, EvaluationError | DetectorFailed):
        _say(str(error))
    elif isinstance(error, ValidationError):
        _say("the data or a saved result is damaged")
    elif isinstance(error, OSError | sa.exc.SQLAlchemyError):
        _say(f"a file could not be used ({type(error).__name__})")
    else:
        _say(f"the evaluation could not go on ({type(error).__name__})")
    return 1


def _handle(parser: argparse.ArgumentParser, args: argparse.Namespace) -> int:
    """Run one command, and give its exit code."""
    _check_options(parser, args)
    commands: dict[str, Callable[[argparse.Namespace, Settings], int]] = {
        "run": _run,
        "estimate": _run,
        "tune": _tune,
        "freeze": _freeze,
        "report": _report,
        "quality": _quality,
    }
    try:
        settings = read_settings()
    except ValueError as error:
        _say(str(error))
        return 1
    try:
        return commands[args.action](args, settings)
    except KeyboardInterrupt:
        _say("stopped; the same command goes on where this one ended")
        return 1
    except Exception as error:
        return _explain(error)


def register(subparsers: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    """Add `recon eval`."""
    parser = subparsers.add_parser(
        "eval",
        help="measure the systems on cases with known answers; --live costs money",
        description="Measure the systems on cases with known answers. Without --live no model is "
        "asked, and `run` only says what it would cost.",
    )
    parser.add_argument(
        "action", nargs="?", choices=_ACTIONS, default="run", help="default: %(default)s"
    )
    parser.add_argument(
        "--split", choices=("development", "test"), default="development", help="which cases"
    )
    parser.add_argument(
        "--arms",
        type=_arms,
        default=_ARMS,
        metavar="LIST",
        help=f"some of {','.join(_ARMS)}; default: all",
    )
    parser.add_argument(
        "--repeats", type=_positive, default=3, metavar="N", help="runs a case; default: 3"
    )
    parser.add_argument(
        "--cases", type=_positive, metavar="N", help="only the first N cases of development"
    )
    parser.add_argument("--model", metavar="NAME", help="another System 2 model, in development")
    parser.add_argument("--effort", metavar="LEVEL", help="low or high, in development")
    parser.add_argument(
        "--no-reduction",
        action="store_true",
        help="leave names and other personal data in what the models see, in development only",
    )
    parser.add_argument(
        "--live", action="store_true", help="ask the real models, which needs keys and costs money"
    )
    parser.add_argument(
        "--max-usd", type=_dollars, metavar="DOLLARS", help="with --live: the most it may spend"
    )
    parser.add_argument(
        "--data", type=Path, default=DATA_DIR, metavar="DIR", help="another data folder"
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        default=DATA_DIR.parent / "evaluation" / "manifest.json",
        metavar="FILE",
        help="another place for the frozen manifest",
    )
    parser.add_argument("--json", action="store_true", help="with report or quality: as JSON")
    parser.add_argument(
        "--out", type=Path, metavar="FILE", help="with report or quality: into a file"
    )
    parser.set_defaults(handler=partial(_handle, parser))
