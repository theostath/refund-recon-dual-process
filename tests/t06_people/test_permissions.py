"""The table of actions and roles in section 6 (AC-24)."""

import pickle
from typing import get_args

import pytest
import sqlalchemy as sa
from t06_support import CLI, ROLES, actor_of, add_user

from recon.identity import change_role, disable_user
from recon.permissions import Action, PermissionDenied, require, role_allows
from recon.store import read_session, write_session

YES, NO = True, False

# Written by hand from the contract. Columns: viewer, operator, approver, senior approver, admin.
TABLE: dict[str, tuple[bool, bool, bool, bool, bool]] = {
    "view": (YES, YES, YES, YES, YES),
    "ask": (YES, YES, YES, YES, YES),  # about a case: D-20 of specs/spec-ask-about-case.md
    "start_run": (NO, YES, NO, NO, NO),
    "open_book": (NO, YES, NO, NO, NO),
    "cancel_case": (NO, YES, NO, NO, NO),
    "kill_worker": (NO, YES, NO, NO, NO),
    "restart_worker": (NO, YES, NO, NO, NO),
    "arm_crash_point": (NO, YES, NO, NO, NO),
    "decide": (NO, NO, YES, YES, NO),
    "decide_senior": (NO, NO, NO, YES, NO),
    "manage_users": (NO, NO, NO, NO, YES),
    "manage_clients": (NO, NO, NO, NO, YES),
    "read_audit": (NO, NO, NO, NO, YES),
}
COLUMNS = ("viewer", "operator", "approver", "senior_approver", "admin")
PAIRS = [
    (action, role, allowed)
    for action, row in TABLE.items()
    for role, allowed in zip(COLUMNS, row, strict=True)
]


def refusal(engine: sa.Engine, actor: str, action: str) -> str | None:
    """The code with which an action is refused, or None if it is allowed."""
    with read_session(engine) as session:
        try:
            require(session, actor=actor, action=action)
        except PermissionDenied as error:
            assert str(error).strip()
            return error.code
    return None


def test_the_table_here_covers_every_action_and_role() -> None:
    assert set(get_args(Action)) == set(TABLE)
    assert COLUMNS == ROLES


@pytest.mark.parametrize(("action", "role", "allowed"), PAIRS)
def test_every_action_with_every_role(action: str, role: str, allowed: bool) -> None:
    assert role_allows(action, role) is allowed


@pytest.mark.parametrize(
    ("action", "role"),
    [
        ("fly", "admin"),
        ("", "admin"),
        ("VIEW", "admin"),
        ("view", "root"),
        ("view", ""),
        ("view", "Admin"),
        ("fly", "root"),
    ],
)
def test_an_unknown_action_or_role_is_refused(action: str, role: str) -> None:
    assert role_allows(action, role) is False


@pytest.mark.parametrize("column", range(len(COLUMNS)), ids=COLUMNS)
def test_accounts_get_what_their_role_allows(engine: sa.Engine, column: int) -> None:
    actor = actor_of(add_user(engine, "ada", ROLES[column]))
    found = {action: refusal(engine, actor, action) for action in TABLE}
    assert found == {action: None if row[column] else "role" for action, row in TABLE.items()}
    assert refusal(engine, actor, "fly") == "role"


def test_the_command_line_can_only_manage(engine: sa.Engine) -> None:
    allowed = {action for action in TABLE if refusal(engine, CLI, action) is None}
    assert allowed == {"manage_users", "manage_clients", "read_audit"}
    assert refusal(engine, CLI, "fly") == "role"


@pytest.mark.parametrize("kind", ["client:{}", "system:{}", "agent:{}", "{}", "USER:{}", ""])
def test_other_actors_are_refused_everything(engine: sa.Engine, kind: str) -> None:
    """Even when they carry the ID of an admin."""
    actor = kind.format(add_user(engine, "ada", "admin").id)
    assert {refusal(engine, actor, action) for action in TABLE} == {"role"}


def test_an_unknown_account_is_refused(engine: sa.Engine) -> None:
    add_user(engine, "ada", "admin")
    for actor in ("user:nobody", "user:ada", "user:"):
        assert refusal(engine, actor, "view") == "inactive"


def test_a_disabled_account_is_refused_at_once(engine: sa.Engine) -> None:
    user = add_user(engine, "ada", "admin")
    with write_session(engine) as session:
        require(session, actor=actor_of(user), action="view")
        disable_user(session, user_id=user.id, actor=CLI)
        with pytest.raises(PermissionDenied) as caught:
            require(session, actor=actor_of(user), action="view")
    assert caught.value.code == "inactive"
    assert refusal(engine, actor_of(user), "view") == "inactive"


def test_a_new_role_counts_at_once(engine: sa.Engine) -> None:
    user = add_user(engine, "ada", "operator")
    with write_session(engine) as session:
        require(session, actor=actor_of(user), action="start_run")
        change_role(session, user_id=user.id, role="approver", actor=CLI)
        require(session, actor=actor_of(user), action="decide")
        with pytest.raises(PermissionDenied) as caught:
            require(session, actor=actor_of(user), action="start_run")
    assert caught.value.code == "role"


def test_a_refusal_survives_pickling(engine: sa.Engine) -> None:
    """DBOS saves the errors of a step with pickle."""
    with read_session(engine) as session, pytest.raises(PermissionDenied) as caught:
        require(session, actor="user:nobody", action="view")
    copy = pickle.loads(pickle.dumps(caught.value))  # noqa: S301
    assert isinstance(copy, PermissionDenied)
    assert (copy.code, str(copy)) == ("inactive", str(caught.value))
