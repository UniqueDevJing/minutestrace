"""Application factory: middleware, exception handlers and route wiring.

create_app is the only place that knows how the HTTP layer is assembled.
Everything else in app.api is a module with one job, so the wiring order
(middleware order, router order, lifespan hooks) is visible at a glance."""
from __future__ import annotations

import sys
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from ..database import SessionLocal, engine, init_db
from ..mcp_server import build_mcp_http_app, create_mcp_server
from ..observability import configure_logging
from ..observability.tracing import instrument_sqlalchemy, setup_tracing
from ..seed import seed
from ..settings import settings
from .middleware import (
    BodyLimitMiddleware,
    RequestIDMiddleware,
    SecurityHeadersMiddleware,
    register_exception_handlers,
)
from .routers import ROUTERS

# Structured JSON logging is installed at import time so that start-up
# messages are machine-readable too.  Under pytest the root logger is
# owned by the test runner, so we leave it alone.
if "pytest" not in sys.modules:
    configure_logging(getattr(settings, "log_level", "INFO"))


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    with SessionLocal() as db:
        seed(db)
    setup_tracing(app)
    instrument_sqlalchemy(engine)
    mcp_instance = create_mcp_server()
    app.state.mcp_http_app = build_mcp_http_app(mcp_instance)
    async with mcp_instance.session_manager.run():
        yield


def create_app() -> FastAPI:
    app = FastAPI(
        title="MinutesTrace API",
        version="1.0.0",
        description="Evidence-linked meeting intelligence with human-controlled Agent review.",
        lifespan=lifespan,
        # Interactive API discovery is useful locally but must not be public in production.
        docs_url=None if settings.environment.lower() in {"production", "prod"} else "/docs",
        redoc_url=None if settings.environment.lower() in {"production", "prod"} else "/redoc",
        openapi_url=None if settings.environment.lower() in {"production", "prod"} else "/openapi.json",
    )
    # Middleware order in Starlette is "last added runs first".  The request id
    # must be established before anything that logs, and the body limit must
    # run before the router reads the body.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://127.0.0.1:5173", "http://localhost:5173"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_middleware(SecurityHeadersMiddleware, hsts=settings.environment.lower() in {"production", "prod"})
    app.add_middleware(
        BodyLimitMiddleware,
        max_bytes=settings.max_json_body_bytes,
        # The upload endpoint is bounded by its own per-file limit check.
        exempt_suffixes=("/assets",),
    )
    app.add_middleware(RequestIDMiddleware)
    register_exception_handlers(app)
    for router in ROUTERS:
        app.include_router(router)

    async def _mcp_asgi(scope, receive, send):
        http_app = getattr(app.state, "mcp_http_app", None)
        if http_app is None:
            mcp_instance = create_mcp_server()
            http_app = build_mcp_http_app(mcp_instance)
            app.state.mcp_http_app = http_app
        await http_app(scope, receive, send)

    app.mount("/mcp", _mcp_asgi)
    return app


app = create_app()

__all__ = ["app", "create_app", "lifespan"]
