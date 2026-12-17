"""One pagination contract for every list endpoint.

The list endpoints used to answer with "the first N rows that exist" and
report ``total`` as *the length of that page* -- a number that is wrong
by construction, and that silently made the 201st meeting unreachable.
Filtering happened in Python after the limit, so a search could only ever
find meetings that were already on the first page.

With this module every list endpoint takes the same two parameters,
counts the *filtered* set in SQL and returns a stable envelope::

    {
      "items": [...],
      "total": 137,          # the real number of matching rows
      "page": 2,
      "page_size": 20,
      "pages": 7
    }
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Sequence

from sqlalchemy import func, select
from sqlalchemy.orm import Session

DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 100


@dataclass(frozen=True)
class PageRequest:
    """A validated page request."""

    page: int
    page_size: int

    @property
    def offset(self) -> int:
        return (self.page - 1) * self.page_size

    @property
    def limit(self) -> int:
        return self.page_size


def page_request(page: int | None = None, page_size: int | None = None) -> PageRequest:
    """Clamp the requested page into the supported range."""
    size = DEFAULT_PAGE_SIZE if page_size in (None, 0) else int(page_size)
    size = max(1, min(size, MAX_PAGE_SIZE))
    number = 1 if page in (None, 0) else int(page)
    number = max(1, number)
    return PageRequest(page=number, page_size=size)


def count_rows(db: Session, statement) -> int:
    """The number of rows a (filtered) statement would return."""
    counter = statement.order_by(None).options().subquery()
    return int(db.scalar(select(func.count()).select_from(counter)) or 0)


def page_envelope(items: Sequence[Any], total: int, request: PageRequest) -> dict[str, Any]:
    """The response shape every list endpoint returns."""
    pages = (total + request.page_size - 1) // request.page_size if request.page_size else 0
    return {
        "items": list(items),
        "total": total,
        "page": request.page,
        "page_size": request.page_size,
        "pages": pages,
    }


__all__ = [
    "DEFAULT_PAGE_SIZE",
    "MAX_PAGE_SIZE",
    "PageRequest",
    "count_rows",
    "page_envelope",
    "page_request",
]
