import asyncio
import json
import os
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from backend import runner
from backend.core.event_loop import running_loop_name
from backend.core.logging import (
    configure_event_loop_logging,
    get_logger,
    new_request_id,
    reset_request_id,
    set_request_id,
)
from backend.core.resources import get_resource_snapshot, pressure_reason
from backend.core.tasks import run_background_task
from backend.core.worker import (
    background_maintenance,
    pass_payment_reconciliation_loop,
    sync_leaderboard_periodic,
)
from backend.database import seal_db
from backend.runner import start_bots, stop_bots
from backend.webapp.api import router as api_router
from backend.webapp.errors import error_response
from backend.webapp.ws import router as ws_router
from config import config

LOGGER = get_logger(__name__)

# Constant security response headers sent on every HTTP response. Built once at
# import time instead of re-allocated per request.
_CONTENT_SECURITY_POLICY = (
    "default-src 'self'; "
    "base-uri 'self'; "
    "object-src 'none'; "
    "img-src 'self' data: https: http:; "
    "media-src 'self' https:; "
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
    "font-src 'self' data: https://fonts.gstatic.com; "
    "script-src 'self' https://telegram.org https://*.telegram.org; "
    "connect-src 'self' https: wss:; "
    "frame-ancestors https://web.telegram.org https://*.telegram.org"
)
_HTTP_SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Content-Security-Policy": _CONTENT_SECURITY_POLICY,
}


@asynccontextmanager
async def lifespan(app: FastAPI):

    configure_event_loop_logging()
    LOGGER.info("Event loop: %s", running_loop_name())

    bot_task = run_background_task(start_bots(), name="bot-startup")
    sync_task = run_background_task(sync_leaderboard_periodic(), name="leaderboard-sync")
    worker_task = run_background_task(background_maintenance(), name="background-maintenance")
    payment_reconcile_task = run_background_task(
        pass_payment_reconciliation_loop(), name="pass-payment-reconciliation"
    )

    try:
        yield
    finally:
        bot_task.cancel()
        sync_task.cancel()
        worker_task.cancel()
        payment_reconcile_task.cancel()
        await asyncio.gather(
            bot_task,
            sync_task,
            worker_task,
            payment_reconcile_task,
            return_exceptions=True,
        )
        await stop_bots()


app = FastAPI(
    title="Telegram WebApp API", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan
)


@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(request: Request, exc: StarletteHTTPException):
    return error_response(
        request,
        status_code=exc.status_code,
        detail=exc.detail,
        headers=exc.headers,
        fallback_message="Request failed",
    )


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    return error_response(
        request,
        status_code=422,
        detail=exc.errors(),
        code="validation_error",
        fallback_message="Validation failed",
    )


@app.exception_handler(json.JSONDecodeError)
async def json_decode_exception_handler(request: Request, exc: json.JSONDecodeError):
    return error_response(
        request,
        status_code=400,
        detail="Malformed JSON body",
        code="malformed_json",
        fallback_message="Malformed JSON body",
    )


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    LOGGER.error("Unhandled API exception", exc_info=(type(exc), exc, exc.__traceback__))
    return error_response(
        request,
        status_code=500,
        detail="Internal server error. Please contact support if the issue persists.",
        code="internal_error",
        fallback_message="Internal server error",
    )


_cors_origins = ["https://web.telegram.org"]
if config.WEB_APP_URL:
    _cors_origins.append(config.WEB_APP_URL.rstrip("/"))

app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-Request-ID"],
)


app.add_middleware(GZipMiddleware, minimum_size=1000)


@app.middleware("http")
async def add_security_headers(request: Request, call_next):

    request_id = request.headers.get("X-Request-ID") or new_request_id()
    request.state.request_id = request_id
    context_token = set_request_id(request_id)
    started = time.perf_counter()
    try:
        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        for header_name, header_value in _HTTP_SECURITY_HEADERS.items():
            response.headers[header_name] = header_value
        duration_ms = (time.perf_counter() - started) * 1000
        log = LOGGER.debug if request.url.path in {"/healthz", "/readyz"} else LOGGER.info
        log(
            "HTTP %s %s -> %s %.2fms",
            request.method,
            request.url.path,
            response.status_code,
            duration_ms,
        )

        return response
    except Exception:
        duration_ms = (time.perf_counter() - started) * 1000
        LOGGER.exception(
            "HTTP %s %s failed after %.2fms", request.method, request.url.path, duration_ms
        )
        raise
    finally:
        reset_request_id(context_token)


@app.get("/healthz")
async def health_check():
    return {"status": "ok"}


@app.get("/readyz")
async def readiness_check():
    checks = {"mongo": "ok", "cache": "in-memory", "bots": runner.STARTUP_STATE}
    status_code = 200
    if runner.STARTUP_STATE != "started":
        status_code = 503

    try:
        await seal_db.ping()
    except Exception as e:
        checks["mongo"] = "error"
        LOGGER.warning("Readiness mongo check failed: %s", type(e).__name__)
        status_code = 503

    try:
        snapshot = get_resource_snapshot()
        reason = pressure_reason(snapshot)
        checks["resources"] = "degraded" if reason else "ok"
        if reason == "hard_memory_limit":
            status_code = 503
            LOGGER.warning("Readiness degraded: hard memory limit")
        elif reason:
            LOGGER.info("Readiness resource pressure: %s", reason)
    except Exception as e:
        checks["resources"] = "error"
        LOGGER.warning("Readiness resource check failed: %s", type(e).__name__)

    return JSONResponse(
        status_code=status_code,
        content={"status": "ok" if status_code == 200 else "degraded", "checks": checks},
    )


api_version_prefix = config.API_VERSION_PREFIX
app.include_router(api_router, prefix=f"/api/{api_version_prefix}")
app.include_router(ws_router, prefix=f"/api/{api_version_prefix}")


frontend_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "static")
if os.path.exists(frontend_path):
    app.mount(
        "/assets", StaticFiles(directory=os.path.join(frontend_path, "assets")), name="assets"
    )

    @app.get("/{full_path:path}", include_in_schema=False)
    async def serve_frontend(request: Request, full_path: str):
        if full_path.startswith(("api/", "assets/")):
            raise HTTPException(status_code=404, detail="Resource not found")

        index_file = os.path.join(frontend_path, "index.html")
        return FileResponse(index_file)
else:
    LOGGER.warning("Frontend UI unavailable: React build not found.")
