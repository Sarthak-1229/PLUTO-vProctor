"""Main FastAPI application entry point for PLUTO vProctor."""
from __future__ import annotations

from contextlib import asynccontextmanager
import logging
import time
import uuid
from datetime import datetime, timezone
from fastapi import FastAPI, File, Form, Request, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

from backend.app.config import settings
from backend.app.core.errors import (
    SECURITY_HEADERS,
    get_current_request_id,
    register_exception_handlers,
    request_id_ctx,
)
from backend.app.services.job_queue import job_queue

# Configure structured logging
logging.basicConfig(
    level=getattr(logging, settings.LOG_LEVEL.upper(), logging.INFO),
    format="%(asctime)s [%(levelname)s] [Req:%(request_id)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)

# Custom log record factory to include request_id default
old_factory = logging.getLogRecordFactory()


def record_factory(*args, **kwargs):
    record = old_factory(*args, **kwargs)
    if not hasattr(record, "request_id"):
        record.request_id = get_current_request_id()
    return record


logging.setLogRecordFactory(record_factory)
logger = logging.getLogger("pluto.server")

@asynccontextmanager
async def lifespan(app: FastAPI):  # noqa: ARG001
    """Manage application startup and shutdown lifecycle cleanly."""
    logger.info(f"Starting {settings.APP_NAME} in {settings.ENVIRONMENT} mode...")
    settings.validate_runtime_safety()
    from backend.app.core.observability import init_sentry_if_configured
    init_sentry_if_configured()
    from backend.app.db.bootstrap import ensure_database_ready
    ensure_database_ready()
    job_queue.start_workers()
    try:
        yield
    finally:
        job_queue.stop_workers()
        try:
            from backend.app.db.bootstrap import sync_sqlite_to_stratus
            sync_sqlite_to_stratus()
        except Exception as exc:
            logger.warning(f"Shutdown Stratus DB sync warning: {exc}")


app = FastAPI(
    title=settings.APP_NAME,
    version=settings.APP_VERSION,
    description="Production-ready multimodal AI video interview and proctoring engine.",
    lifespan=lifespan,
)
register_exception_handlers(app, cors_origins=settings.CORS_ORIGINS)


# 1. Request-ID Correlation Middleware
class RequestIDMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        req_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())[:8]
        t0 = time.time()

        # Attach request_id and start_time to request state and logging context
        request.state.request_id = req_id
        request.state.start_time = t0
        token = request_id_ctx.set(req_id)
        try:
            response: Response = await call_next(request)
            duration_ms = round((time.time() - t0) * 1000, 2)

            # Inject X-Request-ID and security headers into response
            response.headers["X-Request-ID"] = req_id
            response.headers["X-Response-Time-MS"] = str(duration_ms)
            response.headers.update(SECURITY_HEADERS)
            from backend.app.core.observability import record_http_metric
            record_http_metric(request.method, response.status_code)

            # Log completion (avoiding PII in URL params)
            path = request.url.path
            logger.info("%s %s -> %s (%.2fms)", request.method, path, response.status_code, duration_ms)
            return response
        finally:
            request_id_ctx.reset(token)


app.add_middleware(RequestIDMiddleware)


# 1b. Zoho Catalyst Native SDK Context, First-Request Stratus DB Restore & Auto-Sync Middleware
class CatalystContextMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        try:
            from backend.app.services.catalyst_context import capture_catalyst_headers
            from backend.app.db.bootstrap import ensure_stratus_db_restored_once, schedule_stratus_sync

            fwd_host = request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc
            fwd_proto = request.headers.get("x-forwarded-proto") or request.url.scheme or "https"
            if fwd_host and (".catalystappsail." in fwd_host or ".catalystserverless." in fwd_host):
                fwd_proto = "https"
            origin = f"{fwd_proto}://{fwd_host}" if fwd_host else ""
            if capture_catalyst_headers(request.headers, origin_url=origin) and settings.sqlite_stratus_sync_enabled:
                ensure_stratus_db_restored_once()
        except Exception:
            pass

        response: Response = await call_next(request)

        try:
            if (
                settings.sqlite_stratus_sync_enabled
                and request.method in {"POST", "PUT", "PATCH", "DELETE"}
                and request.url.path.startswith("/api/")
                and 200 <= response.status_code < 300
            ):
                from backend.app.db.bootstrap import schedule_stratus_sync
                schedule_stratus_sync()
        except Exception:
            pass

        return response


app.add_middleware(CatalystContextMiddleware)

# 2. CORS Middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-CSRF-Token", "X-Request-ID", "X-Requested-With"],
)


# 3. Route Registration
from backend.app.routers.admin import router as admin_router
from backend.app.routers.admin_analytics import router as admin_analytics_router
from backend.app.routers.admin_rooms import router as admin_rooms_router
from backend.app.routers.analysis import router as analysis_router
from backend.app.routers.auth import router as auth_router
from backend.app.routers.candidate import router as candidate_router
from backend.app.routers.candidate_roadmap import router as candidate_roadmap_router
from backend.app.routers.interview import router as interview_router
from backend.app.routers.jobs import router as jobs_router
from backend.app.routers.market import router as market_router
from backend.app.routers.question_sets import router as question_sets_router
from backend.app.routers.report import router as report_router
from backend.app.routers.resume import router as resume_router
from backend.app.routers.resumes import router as resumes_router
from backend.app.routers.rooms import router as rooms_router
from backend.app.routers.settings import router as settings_router
from backend.app.routers.worker_media import router as worker_media_router

app.include_router(auth_router)
app.include_router(candidate_router)
app.include_router(candidate_roadmap_router)
app.include_router(admin_router)
app.include_router(admin_analytics_router)
app.include_router(admin_rooms_router)
app.include_router(rooms_router)
app.include_router(question_sets_router)
app.include_router(jobs_router)
app.include_router(market_router)
app.include_router(resume_router)
app.include_router(resumes_router)
app.include_router(interview_router)
app.include_router(analysis_router)
app.include_router(report_router)
app.include_router(settings_router)
app.include_router(worker_media_router)


@app.post("/api/fixtures/save")
async def save_fixture(
    fixture_id: str = Form(...),
    video_file: UploadFile = File(...),
    labels_json: str = Form(...),
):
    """Save ground-truth fixture recording and annotation labels (dev/test fixture utility)."""
    import re
    if settings.ENVIRONMENT.strip().lower() == "production" or settings.AUTH_ENABLED:
        from fastapi import HTTPException
        raise HTTPException(status_code=403, detail="Fixture saving is disabled when AUTH_ENABLED or production mode is active.")
    safe_id = re.sub(r"[^A-Za-z0-9_-]", "_", fixture_id).strip("_") or "fixture"
    fixture_dir = settings.BASE_DIR / "backend" / "tests" / "fixtures" / "recordings"
    fixture_dir.mkdir(parents=True, exist_ok=True)
    video_bytes = await video_file.read()
    (fixture_dir / f"{safe_id}.webm").write_bytes(video_bytes)
    (fixture_dir / f"{safe_id}.labels.json").write_text(labels_json, encoding="utf-8")
    return {"status": "ok", "fixture_id": safe_id}


@app.get("/health")
@app.get("/api/health")
def health_check():
    """System liveness health probe."""
    import os
    is_hosted_or_prod = (
        bool(os.environ.get("X_ZOHO_CATALYST_LISTEN_PORT"))
        or settings.ENVIRONMENT.strip().lower() in {"production", "staging"}
    )
    payload = {
        "status": "ok",
        "app_name": settings.APP_NAME,
        "version": settings.APP_VERSION,
        "environment": settings.ENVIRONMENT,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "model": settings.LLM_MODEL,
    }
    if not is_hosted_or_prod:
        payload["ollama_endpoint"] = settings.OLLAMA_BASE_URL
    return payload


@app.get("/metrics")
def prometheus_metrics(request: Request):
    """Prometheus text metrics endpoint (gated by METRICS_TOKEN or admin JWT when configured/auth enabled)."""
    from backend.app.core.observability import render_prometheus_metrics
    from backend.app.db.database import SessionLocal
    from backend.app.services.authorization import ADMIN_ROLES, _extract_bearer_token, resolve_user_from_token
    from backend.app.services.security_service import constant_time_equals

    configured_token = (getattr(settings, "METRICS_TOKEN", "") or "").strip()
    authorized = False
    auth_header = (request.headers.get("authorization") or "").strip()
    if configured_token and auth_header.lower().startswith("bearer "):
        supplied = auth_header.split(" ", 1)[1].strip()
        if constant_time_equals(configured_token, supplied):
            authorized = True
    if not authorized and not settings.AUTH_ENABLED and not configured_token:
        authorized = True
    if not authorized and settings.AUTH_ENABLED:
        with SessionLocal() as db:
            tok = _extract_bearer_token(request)
            if tok:
                try:
                    u = resolve_user_from_token(db, tok)
                    if u and u.role in ADMIN_ROLES:
                        authorized = True
                except Exception:
                    pass
    if not authorized:
        return Response(status_code=403, content="Metrics access denied.\n", media_type="text/plain")

    with SessionLocal() as db:
        text_body = render_prometheus_metrics(db)
    return Response(content=text_body, media_type="text/plain; version=0.0.4")


@app.get("/ready")
@app.get("/api/ready")
def readiness_check(request: Request):
    """System readiness check verifying database, seed data, and storage availability."""
    from fastapi import Request as _Req  # noqa: F401
    from backend.app.db.database import SessionLocal
    from backend.app.services.authorization import ADMIN_ROLES, _extract_bearer_token, resolve_user_from_token

    is_admin = not settings.AUTH_ENABLED
    if settings.AUTH_ENABLED:
        try:
            token = _extract_bearer_token(request)
            if token:
                with SessionLocal() as auth_db:
                    u = resolve_user_from_token(token, auth_db)
                    is_admin = u.role in ADMIN_ROLES
        except Exception:
            is_admin = False

    db_ok = True
    jobs_count = 0
    questions_count = 0
    try:
        from sqlalchemy import text
        from backend.app.db.models import Job, Question
        db = SessionLocal()
        try:
            db.execute(text("SELECT 1"))
            jobs_count = db.query(Job).count()
            questions_count = db.query(Question).count()
        finally:
            db.close()
    except Exception:
        db_ok = False

    storage_ok = settings.STORAGE_DIR.exists()

    catalyst_info = {}
    try:
        from backend.app.services.catalyst_context import get_catalyst_status
        base_status = get_catalyst_status()
        if is_admin:
            from backend.app.services.catalyst_cloud_db import get_cloud_db_status
            from backend.app.services.catalyst_mail import get_mail_metrics
            from backend.app.services.catalyst_zia import get_zia_metrics
            from backend.app.db.bootstrap import get_stratus_db_state

            catalyst_info = {
                **base_status,
                "cloud_db": get_cloud_db_status(),
                "stratus_db": get_stratus_db_state(),
                "zia_ai": get_zia_metrics(),
                "mail": get_mail_metrics(),
            }
        else:
            catalyst_info = {
                "sdk_installed": base_status.get("sdk_installed", False),
                "appsail_runtime": base_status.get("appsail_runtime", False),
                "stratus_mode": base_status.get("stratus_mode", "local_only"),
                "mail_configured": base_status.get("mail_configured", False),
                "quickml_configured": base_status.get("quickml_configured", False),
            }
    except Exception:
        catalyst_info = {}

    from backend.app.services.health_telemetry import health_telemetry

    llm_ready_ok = True
    if getattr(settings, "REQUIRE_LLM_READY", False) and health_telemetry.llm_ok is False:
        llm_ready_ok = False

    is_ready = db_ok and storage_ok and llm_ready_ok
    payload = {
        "status": "ready" if is_ready else "degraded",
        "database": "connected" if db_ok else "unreachable",
        "storage": "available" if storage_ok else "missing",
        "llm_ok": health_telemetry.llm_ok,
        "jobs_count": jobs_count,
        "questions_count": questions_count,
        "catalyst": catalyst_info,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    if not llm_ready_ok:
        return JSONResponse(status_code=503, content=payload)
    return payload


@app.get("/api/stratus/test-sync")
@app.post("/api/stratus/test-sync")
def test_stratus_sync(request: Request):
    """Admin diagnostic endpoint to verify Zoho Stratus connectivity and force a DB backup."""
    from backend.app.db.database import SessionLocal
    from backend.app.services.authorization import ADMIN_ROLES, get_current_user
    from backend.app.core.errors import AppError

    if settings.AUTH_ENABLED:
        with SessionLocal() as auth_db:
            user = get_current_user(request, auth_db)
            if user.role not in ADMIN_ROLES:
                raise AppError(status_code=403, code="forbidden_role", message="Administrator privileges required.")

    from backend.app.services.storage_service import storage_service
    from backend.app.db.bootstrap import sync_sqlite_to_stratus, get_stratus_db_state
    from backend.app.services.catalyst_context import has_catalyst_headers, get_catalyst_app

    storage_service.reset_stratus_probe()

    app_inst = get_catalyst_app(scope="admin")
    probe_content = f"stratus_health_probe_{int(time.time())}".encode("utf-8")
    upload_ok = storage_service.upload_raw_bytes("health_probe.txt", probe_content, content_type="text/plain")
    read_back = storage_service.download_raw_bytes("health_probe.txt")
    read_ok = bool(read_back and read_back == probe_content)

    sync_result = sync_sqlite_to_stratus()
    db_state = get_stratus_db_state()

    user_count = 0
    try:
        from backend.app.db.database import SessionLocal
        from backend.app.db.models import User
        with SessionLocal() as db:
            user_count = db.query(User).count()
    except Exception:
        pass

    return {
        "status": "success" if (upload_ok and sync_result) else "warning",
        "has_catalyst_headers": has_catalyst_headers(),
        "has_catalyst_app": app_inst is not None,
        "stratus_upload_test": upload_ok,
        "stratus_read_test": read_ok,
        "sqlite_sync_result": sync_result,
        "sqlite_user_count": user_count,
        "stratus_db_state": db_state,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


def _resolve_spa_dir():
    """Return compiled SPA static directory when single-origin SPA serving is enabled."""
    import os
    if not settings.SERVE_SPA or os.environ.get("PYTEST_CURRENT_TEST"):
        return None
    for candidate in (
        settings.APP_DIR.parent / "static_dist",
        settings.BASE_DIR / "frontend" / "dist",
    ):
        if (candidate / "index.html").is_file():
            return candidate.resolve()
    return None


@app.get("/")
def root():
    """Serve SPA entry page in single-origin hosted mode, or API welcome JSON otherwise."""
    spa_dir = _resolve_spa_dir()
    if spa_dir is not None:
        from fastapi.responses import FileResponse
        return FileResponse(spa_dir / "index.html", media_type="text/html")
    return {
        "message": f"Welcome to {settings.APP_NAME} API. Visit /docs for OpenAPI documentation.",
        "health": "/api/health",
        "ready": "/api/ready",
    }


@app.get("/{full_path:path}", include_in_schema=False)
def spa_fallback(full_path: str):
    """Serve built SPA assets and client-side routes without intercepting API or health paths."""
    from fastapi import HTTPException
    from fastapi.responses import FileResponse

    clean = full_path.lstrip("/")
    if (
        clean == "api"
        or clean.startswith("api/")
        or clean in {"health", "ready", "docs", "redoc", "openapi.json"}
    ):
        raise HTTPException(status_code=404, detail="Not Found")

    spa_dir = _resolve_spa_dir()
    if spa_dir is None:
        raise HTTPException(status_code=404, detail="Not Found")

    if clean:
        candidate = (spa_dir / clean).resolve()
        try:
            if candidate.is_relative_to(spa_dir) and candidate.is_file():
                return FileResponse(candidate)
        except ValueError:
            raise HTTPException(status_code=404, detail="Not Found")

    return FileResponse(spa_dir / "index.html", media_type="text/html")
