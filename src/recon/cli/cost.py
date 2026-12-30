"""`recon cost`: what the live calls cost, by our own count and by OpenRouter's."""

import argparse
import sys

import httpx2
import sqlalchemy as sa

from recon.config import Settings

_KEY_URL = "https://openrouter.ai/api/v1/key"
_MOST_USD = 5  # AC-15


class _NoAnswer(Exception):
    """OpenRouter's figure is not known; the message has no key and nothing that it sent."""


def _openrouter_nusd(settings: Settings) -> int:
    """What the key has been used for in all, as OpenRouter counts it."""
    from recon._providers import dollars_to_nusd, stripped_key, usable_key
    from recon.outbox import make_client

    if settings.model_mode != "live":
        raise _NoAnswer("OpenRouter was not asked, because MODEL_MODE is replay")
    key = stripped_key(settings.openrouter_api_key)
    if key is None or not usable_key(key):
        raise _NoAnswer("OpenRouter was not asked, because OPENROUTER_API_KEY is not usable")
    try:
        with make_client(None) as client:
            answer = client.get(_KEY_URL, headers={"Authorization": f"Bearer {key}"})
        body = answer.json()
    except httpx2.HTTPError as error:
        raise _NoAnswer(f"OpenRouter could not be asked ({type(error).__name__})") from None
    except (ValueError, RecursionError):
        body = None
    data = body.get("data") if isinstance(body, dict) else None
    usage = dollars_to_nusd(data.get("usage")) if isinstance(data, dict) else None
    if answer.status_code != 200 or usage is None:
        raise _NoAnswer(f"OpenRouter gave no usable answer (status {answer.status_code})")
    return usage


def _cost(args: argparse.Namespace) -> int:
    """Print the totals, and say whether OpenRouter's is within the limit."""
    from recon.cli.eval import read_settings
    from recon.evaluation_base import DOLLAR, dollars, spent_everywhere

    try:
        settings = read_settings()
        found, _ = spent_everywhere(settings.data_dir)
    except ValueError as error:
        print(f"recon: {error}", file=sys.stderr)
        return 1
    except (OSError, sa.exc.SQLAlchemyError) as error:
        print(f"recon: a database could not be read ({type(error).__name__})", file=sys.stderr)
        return 1
    print(f"Live calls with a known cost: {dollars(found.known_nusd)}")
    calls = "1 call has" if found.unknown_calls == 1 else f"{found.unknown_calls} calls have"
    print(f"{calls} an unknown cost, of at most {dollars(found.reserved_nusd)} in all")
    if not args.openrouter:
        return 0
    try:
        used = _openrouter_nusd(settings)
    except _NoAnswer as error:
        print(f"recon: {error}", file=sys.stderr)
        return 1
    within = used <= _MOST_USD * DOLLAR
    print(f"OpenRouter's figure for the key: {dollars(used)}")
    print(f"That is {'within' if within else 'over'} the limit of {dollars(_MOST_USD * DOLLAR)}")
    return 0 if within else 1


def register(subparsers: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    """Add `recon cost`."""
    parser = subparsers.add_parser("cost", help="show what the live model calls cost")
    parser.add_argument(
        "--openrouter", action="store_true", help="also ask OpenRouter what the key was used for"
    )
    parser.set_defaults(handler=_cost)
