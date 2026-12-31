"""FastAPI application factory and ASGI entrypoint."""

from __future__ import annotations

from pathlib import Path

from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from sqlalchemy.orm import Session
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.api.compat import router as compat_router
from app.api.v1.router import api_v1_router
from app.core.config import Settings, get_settings
from app.core.database import get_db
from app.core.exceptions import register_exception_handlers
from app.core.lifespan import build_lifespan
from app.core.logging import configure_logging
from app.core.security import ROLES, SESSION_COOKIE
from app.middleware.access_log import AccessLogMiddleware
from app.middleware.body_limit import BodySizeLimitMiddleware
from app.middleware.request_id import RequestIDMiddleware
from app.middleware.security_headers import SecurityHeadersMiddleware
from app.services.compat_service import get_session_user


def _mount_frontend(app: FastAPI, frontend_dir: Path) -> None:
    """Serve the existing unchanged frontend directly from disk."""

    @app.get("/login", include_in_schema=False)
    def login_page() -> FileResponse:
        return FileResponse(frontend_dir / "login.html")

    def _role_redirect(request: Request, db: Session = Depends(get_db)) -> RedirectResponse:
        user = get_session_user(db, request.cookies.get(SESSION_COOKIE))
        return RedirectResponse(url="/" if user is not None else "/login", status_code=302)

    for role in ROLES:
        app.add_api_route(f"/{role}", _role_redirect, methods=["GET"], include_in_schema=False)

    @app.get("/", include_in_schema=False)
    def app_root(request: Request, db: Session = Depends(get_db)) -> Response:
        user = get_session_user(db, request.cookies.get(SESSION_COOKIE))
        if user is None:
            return RedirectResponse(url="/login", status_code=302)
        shell = frontend_dir / "index.html"
        if not shell.is_file():
            shell = frontend_dir.parent / "server" / "pages" / "index.html"
        return FileResponse(shell)

    app.mount("/", StaticFiles(directory=str(frontend_dir), html=False), name="frontend-static")


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create and configure a FastAPI instance for the given validated settings."""
    cfg = settings or get_settings()
    configure_logging(level=cfg.log_level, environment=cfg.app_env)

    docs_url = f"{cfg.api_v1_prefix}/docs" if cfg.openapi_enabled else None
    redoc_url = f"{cfg.api_v1_prefix}/redoc" if cfg.openapi_enabled else None
    openapi_url = f"{cfg.api_v1_prefix}/openapi.json" if cfg.openapi_enabled else None

    app = FastAPI(
        title=cfg.app_name,
        version=cfg.app_version,
        debug=cfg.app_debug,
        docs_url=docs_url,
        redoc_url=redoc_url,
        openapi_url=openapi_url,
        lifespan=build_lifespan(cfg),
    )
    app.state.settings = cfg

    # Middleware wraps inside-out: last added executes first on incoming requests.
    app.add_middleware(BodySizeLimitMiddleware, max_bytes=cfg.max_request_body_bytes)
    if cfg.allowed_hosts:
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=cfg.allowed_hosts)
    if cfg.cors_allowed_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=cfg.cors_allowed_origins,
            allow_credentials=True,
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
            allow_headers=[
                "Authorization",
                "Content-Type",
                "Idempotency-Key",
                "X-CSRF-Token",
                "X-Centre-ID",
                "X-Request-ID",
                "X-Requested-With",
                "X-Tenant-ID",
            ],
            expose_headers=["X-Request-ID"],
        )
    app.add_middleware(AccessLogMiddleware)
    app.add_middleware(
        SecurityHeadersMiddleware,
        enable_hsts=cfg.app_env in {"staging", "production"},
    )
    app.add_middleware(RequestIDMiddleware)

    register_exception_handlers(app)
    app.include_router(api_v1_router, prefix=cfg.api_v1_prefix)
    app.include_router(compat_router)

    if cfg.frontend_dir:
        fe_path = Path(cfg.frontend_dir)
        if fe_path.is_dir():
            _mount_frontend(app, fe_path)

    return app


def __getattr__(name: str) -> FastAPI:
    """Lazily construct the default ASGI app so importing create_app needs no env vars."""
    if name == "app":
        instance = create_app()
        globals()["app"] = instance
        return instance
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
