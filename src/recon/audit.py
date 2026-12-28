"""Reading the append-only audit log."""

from dataclasses import dataclass
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session

from recon import store
from recon.permissions import require


@dataclass(frozen=True)
class AuditEntry:
    """One row of the audit log."""

    id: int
    at: int
    actor: str
    action: str
    target: str
    detail: dict[str, Any] | None


def read_audit(
    session: Session, *, actor: str, limit: int = 100, before_id: int | None = None
) -> tuple[AuditEntry, ...]:
    """The newest rows first; `before_id` gives the next page."""
    require(session, actor=actor, action="read_audit")
    # SQLite reads a negative limit as no limit at all.
    if limit < 1:
        raise ValueError("the limit is at least 1")
    query = sa.select(store.audit).order_by(store.audit.c.id.desc()).limit(limit)
    if before_id is not None:
        query = query.where(store.audit.c.id < before_id)
    return tuple(AuditEntry(**row) for row in session.execute(query).mappings())
