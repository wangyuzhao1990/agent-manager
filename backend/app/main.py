"""FastAPI application factory.

Run locally:      uvicorn app.main:create_app --factory --reload
Run in cluster:   uvicorn app.main:create_app --factory --host 0.0.0.0 --port 8080
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text

from . import __version__
from .api import admin as admin_api
from .api import auth as auth_api
from .api import catalog as catalog_api
from .api import credentials as credentials_api
from .api import meta as meta_api
from .api import model_names as model_names_api
from .api import tasks as tasks_api
from .config import Settings, get_settings
from .db import Database
from .k8s.jobs import JobManager
from .services import auth as auth_service
from .services.controller import run_sync_loop

logger = logging.getLogger(__name__)


def _configure_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )


def _static_dir(settings: Settings) -> Optional[Path]:
    candidates = []
    if settings.static_dir:
        candidates.append(Path(settings.static_dir).expanduser())
    candidates.extend(
        [
            Path.cwd() / "frontend",
            Path(__file__).resolve().parents[2] / "frontend",
            Path(__file__).resolve().parents[1] / "frontend",
        ]
    )
    for candidate in candidates:
        if (candidate / "index.html").is_file():
            return candidate
    return None


def create_app(
    settings: Optional[Settings] = None,
    *,
    jobs: Optional[JobManager] = None,
    database: Optional[Database] = None,
) -> FastAPI:
    settings = settings or get_settings()
    _configure_logging(settings.log_level)

    database = database or Database(settings)
    database.create_all()
    with database.session() as session:
        auth_service.bootstrap_admin(session, settings)

    jobs = jobs or JobManager(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        stop_event = asyncio.Event()
        app.state.stop_event = stop_event
        controller_task: Optional[asyncio.Task] = None
        if settings.controller_enabled and settings.k8s_mode != "disabled":
            controller_task = asyncio.create_task(run_sync_loop(app), name="test-manager-controller")
        logger.info(
            "%s %s started (env=%s, k8s=%s, namespace=%s)",
            settings.app_name,
            __version__,
            settings.env,
            settings.k8s_mode,
            settings.k8s_namespace,
        )
        try:
            yield
        finally:
            stop_event.set()
            if controller_task is not None:
                try:
                    await asyncio.wait_for(controller_task, timeout=5)
                except asyncio.TimeoutError:
                    controller_task.cancel()
                except Exception:  # noqa: BLE001
                    logger.exception("controller task exited with an error")
            database.dispose()
            logger.info("%s stopped", settings.app_name)

    app = FastAPI(
        title="Test Manager",
        description=(
            "Agent evaluation control plane: accounts, session auth, and Kubernetes "
            "Job orchestration for Codex SDK test images (cc-switch + watchtower)."
        ),
        version=__version__,
        docs_url="/api/docs",
        redoc_url=None,
        openapi_url="/api/openapi.json",
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.db = database
    app.state.jobs = jobs

    if settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origins,
            allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
            allow_headers=["Authorization", "Content-Type"],
            allow_credentials=False,
        )

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response: Response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
        if request.url.path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-store")
        if not request.url.path.startswith("/api/docs"):
            response.headers.setdefault(
                "Content-Security-Policy",
                "default-src 'self'; img-src 'self' data:; style-src 'self'; "
                "script-src 'self'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'",
            )
        return response

    app.include_router(auth_api.router)
    app.include_router(meta_api.router)
    app.include_router(catalog_api.router)
    app.include_router(credentials_api.router)
    app.include_router(model_names_api.router)
    app.include_router(tasks_api.router)
    app.include_router(admin_api.router)

    @app.get("/healthz", include_in_schema=False)
    def healthz() -> dict:
        return {"status": "ok", "version": __version__}

    @app.get("/readyz", include_in_schema=False)
    def readyz(response: Response) -> dict:
        try:
            with database.engine.connect() as connection:
                connection.execute(text("SELECT 1"))
        except Exception:  # noqa: BLE001
            logger.exception("readiness check failed")
            response.status_code = 503
            return {"status": "unavailable", "database": "error"}
        return {
            "status": "ready",
            "database": "ok",
            "k8s_enabled": settings.k8s_mode != "disabled",
        }

    static_dir = _static_dir(settings)
    if static_dir is not None:
        app.mount("/", StaticFiles(directory=str(static_dir), html=True), name="ui")
        logger.info("serving web UI from %s", static_dir)
    else:

        @app.get("/", include_in_schema=False)
        def index_hint() -> dict:
            return {
                "message": "Test Manager API is running, but the web UI was not found.",
                "docs": "/api/docs",
                "health": "/healthz",
            }

    return app


def main() -> None:  # pragma: no cover - CLI convenience
    import uvicorn

    uvicorn.run(
        "app.main:create_app",
        factory=True,
        host="0.0.0.0",
        port=8080,
        reload=False,
    )


if __name__ == "__main__":  # pragma: no cover
    main()
