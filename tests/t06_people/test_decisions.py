"""Who can decide which case (section 6; AC-24, AC-37 and the permission half of AC-40)."""

import pytest
import sqlalchemy as sa
from t06_support import CLI, NOW, WORKER, actor_of, add_client, add_user, place, rows

from recon import store
from recon.clients import revoke_tokens
from recon.domain import Decision, Reason, Role
from recon.identity import change_role, disable_user
from recon.permissions import PermissionDenied, require_decision
from recon.store import NotFound, read_session, write_session

type Case = tuple[int | None, tuple[Reason, ...], str]

# Written by hand: amount at stake, reasons, cause; then the refusal for an approver.
# A senior approver can decide all of them, and every other role none.
CASES: list[tuple[Case, str | None]] = [
    ((0, (), "proposal"), None),
    ((49_999, (), "proposal"), None),
    ((50_000, (), "proposal"), "needs_senior"),
    ((50_001, (), "proposal"), "needs_senior"),
    ((49_999, ("suspected_instruction",), "proposal"), "needs_senior"),
    ((49_999, ("low_confidence", "suspected_instruction"), "proposal"), "needs_senior"),
    ((49_999, (), "book_limit"), "needs_senior"),
    ((50_000, ("suspected_instruction",), "book_limit"), "needs_senior"),
    ((49_999, (), "workflow_error"), None),
    ((None, (), "workflow_error"), "needs_senior"),
    (
        (
            49_999,
            (
                "low_confidence",
                "order_sensitive",
                "notes_contradict",
                "not_enough_evidence",
                "s1_unavailable",
            ),
            "proposal",
        ),
        None,
    ),
]


def refusal(engine: sa.Engine, actor: str, item_id: str) -> str | None:
    """The code with which a decision is refused, or None if it is allowed."""
    with read_session(engine) as session:
        try:
            require_decision(session, actor=actor, review_item_id=item_id)
        except PermissionDenied as error:
            assert str(error).strip()
            return error.code
    return None


@pytest.mark.parametrize(("case", "for_approver"), CASES)
def test_each_case_with_each_role(engine: sa.Engine, case: Case, for_approver: str | None) -> None:
    amount_cents, reasons, cause = case
    item_id = place(engine, amount_cents=amount_cents, reasons=reasons, cause=cause)
    expected: dict[Role, str | None] = {
        "viewer": "role",
        "operator": "role",
        "approver": for_approver,
        "senior_approver": None,
        "admin": "role",
    }
    found = {
        role: refusal(engine, actor_of(add_user(engine, role.replace("_", "-"), role)), item_id)
        for role in expected
    }
    assert found == expected


def test_the_limit_is_the_one_the_run_started_with(engine: sa.Engine) -> None:
    approver = actor_of(add_user(engine, "ada", "approver"))
    below = place(engine, amount_cents=9_999, high_value_cents=10_000)
    at_limit = place(engine, amount_cents=10_000, high_value_cents=10_000)
    assert refusal(engine, approver, below) is None
    assert refusal(engine, approver, at_limit) == "needs_senior"


@pytest.mark.parametrize("role", ["approver", "senior_approver"])
def test_nobody_decides_a_run_they_started(engine: sa.Engine, role: Role) -> None:
    """The person was an operator then, and is an approver now."""
    user = add_user(engine, "olivia", "operator")
    other = add_user(engine, "ada", role)
    item_id = place(engine, amount_cents=100, started_by=actor_of(user))
    with write_session(engine) as session:
        change_role(session, user_id=user.id, role=role, actor=CLI)
    assert refusal(engine, actor_of(user), item_id) == "own_run"
    assert refusal(engine, actor_of(other), item_id) is None
    assert refusal(engine, actor_of(user), place(engine, amount_cents=100)) is None


@pytest.mark.parametrize("role", ["approver", "senior_approver"])
@pytest.mark.parametrize("named_in", ["client_id", "started_by"])
def test_nobody_decides_what_their_client_started(
    engine: sa.Engine, role: Role, named_in: str
) -> None:
    owner = add_user(engine, "olivia", role)
    other = add_user(engine, "ada", role)
    client = add_client(engine, owner)
    others_client = add_client(engine, other)

    def outside_case(client_id: str) -> str:
        if named_in == "client_id":
            return place(engine, amount_cents=100, client_id=client_id, started_by="system:service")
        return place(engine, amount_cents=100, started_by=f"client:{client_id}")

    item_id = outside_case(client.id)
    assert refusal(engine, actor_of(owner), item_id) == "own_client"
    assert refusal(engine, actor_of(other), item_id) is None
    assert refusal(engine, actor_of(owner), outside_case(others_client.id)) is None


def test_revoking_a_client_does_not_free_its_cases(engine: sa.Engine) -> None:
    owner = add_user(engine, "olivia", "approver")
    client = add_client(engine, owner)
    item_id = place(engine, started_by=f"client:{client.id}", client_id=client.id)
    with write_session(engine) as session:
        revoke_tokens(session, client_id=client.id, actor=CLI, now_ms=NOW)
        session.execute(sa.update(store.clients).values(disabled_at=NOW))
    assert refusal(engine, actor_of(owner), item_id) == "own_client"


def test_only_people_decide(engine: sa.Engine) -> None:
    senior = add_user(engine, "sam", "senior_approver")
    item_id = place(engine)
    assert refusal(engine, actor_of(senior), item_id) is None
    for actor in (CLI, WORKER, "agent:system2", f"client:{senior.id}", senior.id, ""):
        assert refusal(engine, actor, item_id) == "role"
    assert refusal(engine, "user:nobody", item_id) == "inactive"


def test_an_unknown_item_is_not_found(engine: sa.Engine) -> None:
    approver = actor_of(add_user(engine, "ada", "approver"))
    with read_session(engine) as session, pytest.raises(NotFound):
        require_decision(session, actor=approver, review_item_id="nothing")


@pytest.mark.parametrize("change", ["disabled", "demoted"])
def test_a_change_before_posting_counts(engine: sa.Engine, change: str) -> None:
    """The posting transaction checks again, and goes on to void the decision."""
    user = add_user(engine, "ada", "approver")
    actor = actor_of(user)
    item_id = place(engine)
    with write_session(engine) as session:
        require_decision(session, actor=actor, review_item_id=item_id)
        store.queue_decision(
            session, review_item_id=item_id, decision=Decision(kind="approve"), actor=actor
        )
        require_decision(session, actor=actor, review_item_id=item_id)
        if change == "disabled":
            disable_user(session, user_id=user.id, actor=CLI, now_ms=NOW)
        else:
            change_role(session, user_id=user.id, role="viewer", actor=CLI, now_ms=NOW)
        with pytest.raises(PermissionDenied) as caught:
            require_decision(session, actor=actor, review_item_id=item_id)
        new_item = store.void_decision(
            session, review_item_id=item_id, reason=caught.value.code, actor=WORKER
        )
    assert caught.value.code == ("inactive" if change == "disabled" else "role")
    (saved,) = rows(engine, "decisions")
    assert (saved["status"], saved["void_reason"]) == ("void", caught.value.code)
    assert refusal(engine, actor_of(add_user(engine, "ben", "approver")), new_item) is None


def test_the_book_limit_still_counts_after_a_second_void(engine: sa.Engine) -> None:
    senior = actor_of(add_user(engine, "sam", "senior_approver"))
    approver = actor_of(add_user(engine, "ada", "approver"))
    item_id = place(engine, amount_cents=100)
    assert refusal(engine, approver, item_id) is None
    for reason in ("book_limit", "inactive", "role"):
        with write_session(engine) as session:
            store.queue_decision(
                session, review_item_id=item_id, decision=Decision(kind="reject"), actor=senior
            )
            item_id = store.void_decision(
                session, review_item_id=item_id, reason=reason, actor=WORKER
            )
        assert refusal(engine, approver, item_id) == "needs_senior"
        assert refusal(engine, senior, item_id) is None


def test_each_refusal_has_its_own_sentence(engine: sa.Engine) -> None:
    ada = add_user(engine, "ada", "approver")
    viewer = add_user(engine, "vic", "viewer")
    client = add_client(engine, ada)
    situations = {
        "inactive": ("user:nobody", place(engine)),
        "role": (actor_of(viewer), place(engine)),
        "own_run": (actor_of(ada), place(engine, started_by=actor_of(ada))),
        "own_client": (actor_of(ada), place(engine, started_by=f"client:{client.id}")),
        "needs_senior": (actor_of(ada), place(engine, amount_cents=50_000)),
    }
    messages: dict[str, str] = {}
    for code, (actor, item_id) in situations.items():
        with read_session(engine) as session, pytest.raises(PermissionDenied) as caught:
            require_decision(session, actor=actor, review_item_id=item_id)
        assert caught.value.code == code
        messages[code] = str(caught.value)
        for hidden in (ada.id, viewer.id, client.id, item_id):
            assert hidden not in messages[code]
    assert len(set(messages.values())) == len(situations)
