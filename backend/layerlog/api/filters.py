"""Filters shared by the print lists (Print history and the Library)."""

from __future__ import annotations

from fastapi import HTTPException
from sqlalchemy import and_, func, not_, or_

from ..models import Job
from ..services.jobs import FAILED_STATUSES

HIDEABLE = ("failed", "cancelled")


def hide_clause(hide: str | None):
    """WHERE clause leaving out prints with the given results ("failed", "cancelled"), or None.

    Written to be NULL-safe: a plain NOT over the result filters would drop every print
    without a manual outcome, because NOT (NULL OR false) is NULL in SQL."""
    names = {h.strip().lower() for h in (hide or "").split(",") if h.strip()}
    unknown = names - set(HIDEABLE)
    if unknown:
        raise HTTPException(400, f"hide accepts {', '.join(HIDEABLE)}; got {', '.join(sorted(unknown))}")
    outcome = func.coalesce(Job.outcome, "")
    clauses = []
    if "failed" in names:
        clauses.append(not_(or_(outcome == "failed", Job.status.in_(FAILED_STATUSES) & Job.outcome.is_(None))))
    if "cancelled" in names:
        clauses.append(not_((Job.status == "cancelled") & Job.outcome.is_(None)))
    return and_(*clauses) if clauses else None
