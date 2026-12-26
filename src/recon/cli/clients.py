"""`recon clients`: clients of the outside interfaces, and their tokens."""

import argparse
import sys
from typing import get_args

import sqlalchemy as sa

from recon import clients, identity, store
from recon.cli.users import ACTOR, QuietParser, existing_user, run_command


def _create(args: argparse.Namespace) -> int:
    """Create a client and show its ID."""

    def action(engine: sa.Engine) -> None:
        owner = existing_user(engine, args.owner)
        with store.write_session(engine) as session:
            client = clients.create_client(session, name=args.name, owner_id=owner.id, actor=ACTOR)
        print(client.id)

    return run_command(action)


def _issue(args: argparse.Namespace) -> int:
    """Issue a token and show it once."""

    def action(engine: sa.Engine) -> None:
        with store.write_session(engine) as session:
            issued = clients.issue_token(
                session,
                client_id=args.client_id,
                interface=args.interface,
                scopes=args.scope,
                actor=ACTOR,
            )
        # Printed only after the commit, so that a shown token always works.
        print(issued.token)

    return run_command(action)


def _revoke(args: argparse.Namespace) -> int:
    """End a client's tokens."""

    def action(engine: sa.Engine) -> None:
        with store.write_session(engine) as session:
            count = clients.revoke_tokens(
                session, client_id=args.client_id, interface=args.interface, actor=ACTOR
            )
        print(f"recon: tokens revoked: {count}", file=sys.stderr)

    return run_command(action)


def _list(_args: argparse.Namespace) -> int:
    """Show every client."""

    def action(engine: sa.Engine) -> None:
        with store.read_session(engine) as session:
            owners = {user.id: user.username for user in identity.list_users(session)}
            found = clients.list_clients(session)
        for client in found:
            print(f"{client.id} {client.name} {owners[client.owner_id]}")

    return run_command(action)


def register(subparsers: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    """Add `recon clients` and its commands."""
    parser = subparsers.add_parser("clients", help="manage clients and their tokens")
    commands = parser.add_subparsers(dest="action", required=True, parser_class=QuietParser)
    interfaces = get_args(clients.Interface)

    create = commands.add_parser("create", help="create a client for a person")
    create.add_argument("name")
    create.add_argument("--owner", required=True, metavar="USERNAME")
    create.set_defaults(handler=_create)

    issue = commands.add_parser("issue", help="issue a token, shown once")
    issue.add_argument("client_id")
    issue.add_argument("--interface", required=True, choices=interfaces)
    issue.add_argument("--scope", required=True, action="append", help="may be repeated")
    issue.set_defaults(handler=_issue)

    revoke = commands.add_parser("revoke", help="revoke a client's tokens")
    revoke.add_argument("client_id")
    revoke.add_argument("--interface", choices=interfaces)
    revoke.set_defaults(handler=_revoke)

    show = commands.add_parser("list", help="list clients")
    show.set_defaults(handler=_list)
