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
    return app


app = create_app()

__all__ = ["app", "create_app", "lifespan"]
