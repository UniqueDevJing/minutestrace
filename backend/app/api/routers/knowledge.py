"""Cross-meeting retrieval over approved minutes only."""

from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from ...database import get_db
from ...models import User
from ...knowledge import (
    ask_approved,
    list_decision_updates,
    search_approved_with_report,
)
from ...observability.metrics import observe_search
from ...schemas import KnowledgeAsk
from ...settings import settings
from ..dependencies import current_user
from ..guards import _rate_limit

router = APIRouter()


@router.post("/knowledge/ask")
def knowledge_ask(payload: KnowledgeAsk, db: Session = Depends(get_db), user: User = Depends(current_user)) -> dict[str, Any]:
    """Answer only from latest approved minutes, with forced citations.

    No evidence above the relevance floor -> ``refused: true`` and no
    citations; the API never fabricates an answer from drafts.
    """
    _rate_limit(f"expensive:{user.id}", settings.expensive_rate_limit_per_minute)
    return ask_approved(
        db,
        user,
        payload.question.strip(),
        limit=payload.limit,
        strategy=payload.strategy,
    )


@router.get("/knowledge/search")
def knowledge_search(
    q: str = Query(min_length=2, max_length=500),
    limit: int = Query(default=5, ge=1, le=20),
    strategy: str = Query(default="", pattern="^(|auto|bm25|lexical|hybrid)$"),
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
) -> dict[str, Any]:
    _rate_limit(f"expensive:{user.id}", settings.expensive_rate_limit_per_minute)
    started = time.perf_counter()
    hits, report = search_approved_with_report(
        db, user, q.strip(), limit=limit, strategy=strategy
    )
    observe_search(report.get("strategy", "bm25"), time.perf_counter() - started, hits=len(hits))
    return {
        "query": q,
        "scope": "latest approved minutes of visible meetings only",
        "hits": hits,
        # Which channels ran and what they produced.  A ranking that
        # cannot be explained is a ranking nobody can trust.
        "retrieval": report,
    }


@router.get("/knowledge/decisions/updates")
def knowledge_decision_updates(
    limit: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
) -> dict[str, Any]:
    """The decisions of the workspace that a later meeting replaced.

    The retrieval marks a stale hit when somebody happens to ask for it.
    This list answers the other half of the question -- "what did we
    change lately?" -- so that a reader learns about an outdated
    conclusion without having to remember its old wording first.
    """
    updates = list_decision_updates(db, user, limit=limit)
    return {
        "updates": updates,
        "count": len(updates),
        "scope": "approved minutes of visible meetings in this workspace only",
    }
