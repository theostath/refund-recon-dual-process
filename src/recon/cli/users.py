"""`recon users`: local accounts, managed by whoever has a shell on the machine."""

import argparse
import secrets
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import get_args

import sqlalchemy as sa

from recon import identity, store
from recon.config import load_settings
from recon.domain import Role
from recon.permissions import PermissionDenied

ACTOR = "cli:local"

_DEMO: tuple[tuple[str, Role], ...] = (
    ("demo-viewer", "viewer"),
    ("demo-operator", "operator"),
    ("demo-approver", "approver"),
    ("demo-senior-approver", "senior_approver"),
    ("demo-admin", "admin"),
)
# 18 bytes make 24 characters.
_PASSWORD_BYTES = 18


class QuietParser(argparse.ArgumentParser):
    """A parser that does not repeat unexpected arguments, which may be a password."""

    def parse_known_args(  # type: ignore[override]
        self, args: Sequence[str] | None = None, namespace: argparse.Namespace | None = None
    ) -> tuple[argparse.Namespace | None, list[str]]:
        """Fail here, before the top parser can print what was left over."""
        parsed, extras = super().parse_known_args(args, namespace)
        if extras:
            self.error("unexpected arguments (no command takes a password)")
        return parsed, extras


def run_command(action: Callable[[sa.Engine], None]) -> int:
    """Run one command on the application database, and give its exit code."""
    try:
        engine = store.make_engine(load_settings(Path(".env")).app_db_path)
        try:
            store.init_db(engine)
            action(engine)
        finally:
            engine.dispose()
    except (store.StoreError, identity.UserExists, PermissionDenied, ValueError) as error:
        print(f"recon: {error}", file=sys.stderr)
        return 1
    except (OSError, sa.exc.SQLAlchemyError) as error:
        print(f"recon: the database could not be used ({type(error).__name__})", file=sys.stderr)
        return 1
    return 0


def existing_user(engine: sa.Engine, username: str) -> identity.User:
    """The account with this username."""
    with store.read_session(engine) as session:
        user = identity.find_user(session, username=username)
    if user is None:
        raise store.NotFound("there is no user of that name")
    return user


def _create_account(engine: sa.Engine, accounts: Sequence[tuple[str, Role]]) -> list[str]:
    """Create accounts with random passwords, all or none, and give the lines to show."""
    lines = []
    with store.write_session(engine) as session:
        for username, role in accounts:
            password = secrets.token_urlsafe(_PASSWORD_BYTES)
            identity.create_user(
                session, username=username, password=password, role=role, actor=ACTOR
            )
            lines.append(f"{username} {role} {password}")
    return lines


def _create(args: argparse.Namespace) -> int:
    """Create one account and show its password once."""

    def action(engine: sa.Engine) -> None:
        # Printed only after the commit, so that a shown password always works.
        for line in _create_account(engine, [(args.name, args.role)]):
            print(line)

    return run_command(action)


def _demo(_args: argparse.Namespace) -> int:
    """Create the demo accounts that are missing."""

    def action(engine: sa.Engine) -> None:
        with store.read_session(engine) as session:
            taken = {user.username for user in identity.list_users(session)}
        for username, _ in _DEMO:
            if username in taken:
                print(f"recon: {username} exists and is left as it is", file=sys.stderr)
        for line in _create_account(engine, [one for one in _DEMO if one[0] not in taken]):
            print(line)

    return run_command(action)


def _list(_args: argparse.Namespace) -> int:
    """Show every account."""

    def action(engine: sa.Engine) -> None:
        with store.read_session(engine) as session:
            found = identity.list_users(session)
        for user in found:
            state = "active" if user.disabled_at is None else "disabled"
            print(f"{user.username} {user.role} {state}")

    return run_command(action)


def _disable(args: argparse.Namespace) -> int:
    """Disable an account."""

    def action(engine: sa.Engine) -> None:
        user = existing_user(engine, args.name)
        with store.write_session(engine) as session:
            identity.disable_user(session, user_id=user.id, actor=ACTOR)

    return run_command(action)


def _role(args: argparse.Namespace) -> int:
    """Change the role of an account."""

    def action(engine: sa.Engine) -> None:
        user = existing_user(engine, args.name)
        with store.write_session(engine) as session:
            identity.change_role(session, user_id=user.id, role=args.role, actor=ACTOR)

    return run_command(action)


def register(subparsers: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    """Add `recon users` and its commands."""
    users = subparsers.add_parser("users", help="manage local accounts")
    commands = users.add_subparsers(dest="action", required=True, parser_class=QuietParser)
    roles = get_args(Role)

    create = commands.add_parser("create", help="create an account with a random password")
    create.add_argument("name")
    create.add_argument("--role", required=True, choices=roles)
    create.set_defaults(handler=_create)

    demo = commands.add_parser("demo", help="create one account for each role")
    demo.set_defaults(handler=_demo)

    show = commands.add_parser("list", help="list accounts")
    show.set_defaults(handler=_list)

    disable = commands.add_parser("disable", help="disable an account")
    disable.add_argument("name")
    disable.set_defaults(handler=_disable)

    role = commands.add_parser("role", help="change an account's role")
    role.add_argument("name")
    role.add_argument("role", choices=roles)
    role.set_defaults(handler=_role)
