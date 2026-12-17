"""HTTP routers, one module per resource group.

Route registration order is significant only inside a single module (the
review stream routes shadow each other on purpose), so grouping by
resource is safe: no two routes in different modules can match the same
path."""
from __future__ import annotations

from .action_items import router as action_items_router
from .admin import router as admin_router
from .assistant import router as assistant_router
from .assets import router as assets_router
from .audit import router as audit_router
from .auth import router as auth_router
from .dashboard import router as dashboard_router
from .exports import router as exports_router
from .health import router as health_router
from .knowledge import router as knowledge_router
from .meeting_center import router as meeting_center_router
from .meetings import router as meetings_router
from .review import router as review_router
from .transcript import router as transcript_router

ROUTERS = (
    health_router,
    auth_router,
    dashboard_router,
    meeting_center_router,
    assistant_router,
    meetings_router,
    transcript_router,
    review_router,
    knowledge_router,
    action_items_router,
    exports_router,
    admin_router,
    assets_router,
    audit_router,
)

__all__ = ["ROUTERS"]
