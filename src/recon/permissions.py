"""Who may do what: the table of section 6, and the rule for deciding a case."""

from typing import Literal, get_args

import sqlalchemy as sa
from sqlalchemy.orm import Session

from recon import store
from recon.domain import Facts, Role, Scope

Action = Literal[
    "view",
    "ask",
    "start_run",
    "open_book",
    "cancel_case",
    "kill_worker",
    "restart_worker",
    "arm_crash_point",
    "decide",
    "decide_senior",
    "manage_users",
    "manage_clients",
    "read_audit",
]

_ROLES: frozenset[str] = frozenset(get_args(Role))
_OPERATOR: frozenset[str] = frozenset({"operator"})
_APPROVERS: frozenset[str] = frozenset({"approver", "senior_approver"})
_SENIOR: frozenset[str] = frozenset({"senior_approver"})
_ADMIN: frozenset[str] = frozenset({"admin"})

_ALLOWED: dict[str, frozenset[str]] = {
    "view": _ROLES,
    "ask": _ROLES,
    "start_run": _OPERATOR,
    "open_book": _OPERATOR,
    "cancel_case": _OPERATOR,
    "kill_worker": _OPERATOR,
    "restart_worker": _OPERATOR,
    "arm_crash_point": _OPERATOR,
    "decide": _APPROVERS,
    "decide_senior": _SENIOR,
    "manage_users": _ADMIN,
    "manage_clients": _ADMIN,
    "read_audit": _ADMIN,
}
# The roles a client's owner must have for each scope (section 7).
_SCOPE_OWNERS: dict[str, frozenset[str]] = {
    "cases:read": _ROLES,
    "investigations:read": _ROLES,
    "investigations:create": _OPERATOR,
    "reports:read": _ROLES,
}
# A shell on the machine manages accounts and clients, and reads the log.
_COMMAND_LINE = "cli:local"
_COMMAND_LINE_ACTIONS: frozenset[str] = frozenset({"manage_users", "manage_clients", "read_audit"})

_MESSAGES: dict[str, str] = {
    "inactive": "This account does not exist or is disabled.",
    "role": "Your role does not allow this.",
    "own_run": "You cannot decide a case from a run that you started.",
    "own_client": "You cannot decide a case that a client you own started.",
    "needs_senior": "Only a senior approver can decide this case.",
    "scope": "This token does not have the scope for this.",
    "own_role": "Nobody can change their own role.",
}


class PermissionDenied(Exception):
    """An action is refused; `code` says why, and the message is for the console."""

    def __init__(self, code: str) -> None:
        """Take the sentence that belongs to the code."""
        super().__init__(_MESSAGES[code])
        self.code = code

    def __reduce__(self) -> tuple[type["PermissionDenied"], tuple[str]]:
        """Rebuild from the code, which DBOS needs to save the error."""
        return type(self), (self.code,)


def role_allows(action: str, role: str) -> bool:
    """Whether the table lets a role do an action; anything unknown is refused."""
    return role in _ALLOWED.get(action, frozenset())


def scope_allows(scope: str, role: str) -> bool:
    """Whether the owner of a client, with this role, may use a scope such as `Scope`."""
    known: frozenset[str] = frozenset(get_args(Scope))
    return scope in known and role in _SCOPE_OWNERS.get(scope, frozenset())


def _account(session: Session, actor: str) -> tuple[str, str]:
    """ID and present role of the active account that an actor names."""
    kind, separator, user_id = actor.partition(":")
    if kind != "user" or not separator:
        raise PermissionDenied("role")
    query = sa.select(store.users.c.role, store.users.c.disabled_at).where(
        store.users.c.id == user_id
    )
    row = session.execute(query).first()
    if row is None or row.disabled_at is not None:
        raise PermissionDenied("inactive")
    return user_id, str(row.role)


def require(session: Session, *, actor: str, action: str) -> None:
    """Refuse the actor unless the action is allowed to it now."""
    if actor == _COMMAND_LINE:
        if action not in _COMMAND_LINE_ACTIONS:
            raise PermissionDenied("role")
        return
    _, role = _account(session, actor)
    if not role_allows(action, role):
        raise PermissionDenied("role")


def _owns_client(session: Session, user_id: str, run: sa.RowMapping) -> bool:
    """Whether the person owns the client that started the run."""
    named = [] if run["client_id"] is None else [str(run["client_id"])]
    kind, separator, client_id = str(run["started_by"]).partition(":")
    if kind == "client" and separator:
        named.append(client_id)
    owned = sa.exists().where(store.clients.c.id.in_(named), store.clients.c.owner_id == user_id)
    return bool(session.scalar(sa.select(owned)))


def _hit_book_limit(session: Session, item: sa.RowMapping) -> bool:
    """Whether this review item, or one it replaces, was opened by the book limit."""
    cause, previous = item["cause"], item["previous_item_id"]
    while cause != "book_limit" and previous is not None:
        query = sa.select(store.review_items.c.cause, store.review_items.c.previous_item_id).where(
            store.review_items.c.id == previous
        )
        cause, previous = session.execute(query).one()
    return bool(cause == "book_limit")


def _needs_senior(session: Session, item: sa.RowMapping) -> bool:
    """Whether an approver who is not senior must leave this item alone."""
    if "suspected_instruction" in item["reasons"] or _hit_book_limit(session, item):
        return True
    query = sa.select(store.cases.c.facts).where(
        store.cases.c.run_id == item["run_id"], store.cases.c.case_id == item["case_id"]
    )
    facts = session.scalar(query)
    if facts is None:
        return True
    limit = store.load_snapshot(session, run_id=item["run_id"]).limits.high_value_cents
    return Facts.model_validate(facts).amount_at_stake_cents >= limit


def require_decision(session: Session, *, actor: str, review_item_id: str) -> None:
    """Refuse the actor unless it may decide this review item now.

    The state of the case is not looked at.
    """
    require(session, actor=actor, action="decide")
    user_id, role = _account(session, actor)

    query = sa.select(store.review_items).where(store.review_items.c.id == review_item_id)
    item = session.execute(query).mappings().first()
    if item is None:
        raise store.NotFound(f"no review item {review_item_id}")
    run_query = sa.select(store.runs.c.started_by, store.runs.c.client_id).where(
        store.runs.c.id == item["run_id"]
    )
    run = session.execute(run_query).mappings().first()
    if run is None:
        raise store.NotFound(f"no run {item['run_id']}")

    if run["started_by"] == actor:
        raise PermissionDenied("own_run")
    if _owns_client(session, user_id, run):
        raise PermissionDenied("own_client")
    if not role_allows("decide_senior", role) and _needs_senior(session, item):
        raise PermissionDenied("needs_senior")
