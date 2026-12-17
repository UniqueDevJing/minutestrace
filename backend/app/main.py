"""Uvicorn entrypoint: uvicorn app.main:app

The application itself lives in app.api.app; this module stays a thin
shell so the deployment target never changes.  settings and
_rate_buckets are re-exported because they are the process-wide handles
that operators and tests patch."""
from __future__ import annotations

from .api.app import app, create_app
from .api.guards import _rate_buckets
from .settings import settings

__all__ = ["app", "create_app", "settings", "_rate_buckets"]
