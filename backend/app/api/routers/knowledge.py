"""Cross-meeting retrieval over approved minutes only."""

from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from ...database import get_db
from ...models import User
from ...knowledge import ask_approved, search_approved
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
    return ask_approved(db, user, payload.question.strip(), limit=payload.limit)


@router.get("/knowledge/search")
def knowledge_search(
    q: str = Query(min_length=2, max_length=500),
    limit: int = Query(default=5, ge=1, le=20),
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
) -> dict[str, Any]:
    _rate_limit(f"expensive:{user.id}", settings.expensive_rate_limit_per_minute)
    started = time.perf_counter()
    hits = search_approved(db, user, q.strip(), limit=limit)
    observe_search("bm25", time.perf_counter() - started, hits=len(hits))
    return {
        "query": q,
        "scope": "latest approved minutes of visible meetings only",
        "hits": hits,
    }
