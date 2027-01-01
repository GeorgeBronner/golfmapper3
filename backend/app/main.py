import json
import logging
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi_pagination import add_pagination
from prometheus_fastapi_instrumentator import Instrumentator
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from starlette.middleware.cors import CORSMiddleware
from starlette.middleware.gzip import GZipMiddleware

from app.config import settings
from app.database import engine, ensure_columns, ensure_index
from app.limiter import limiter
from app.models import Base
from app.routers import admin, auth, course_requests, garmin_courses, map, password_reset, rankings, user_courses, users

try:
    import sentry_sdk
    from sentry_sdk.integrations.logging import LoggingIntegration

    sentry_sdk_available = True
except ImportError:
    sentry_sdk_available = False


# --- Structured logging ---
class _JsonFormatter(logging.Formatter):
    def format(self, record):
        entry = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "msg": record.getMessage(),
            "module": record.module,
        }
        if record.exc_info:
            entry["exc"] = self.formatException(record.exc_info)
        return json.dumps(entry)


_handler = logging.StreamHandler()
_handler.setFormatter(_JsonFormatter())
logging.basicConfig(handlers=[_handler], level=logging.INFO, force=True)
logger = logging.getLogger(__name__)


# --- Sentry ---
def _init_sentry(dsn: str, traces_sample_rate: float, **options) -> None:
    sentry_sdk.init(
        dsn=dsn,
        environment=settings.ENVIRONMENT,
        traces_sample_rate=traces_sample_rate,
        # The SDK collects nearly everything unless told not to, and this app
        # handles passwords and reset tokens.
        data_collection={
            "user_info": False,
            "cookies": {"mode": "off"},
            # Adds the proxy headers that carry the client IP to the built-in denylist.
            "http_headers": {"request": {"mode": "denylist", "terms": ["forwarded", "-ip"]}},
            "http_bodies": [],
            "url_query_params": {"mode": "off"},
            "database_query_data": False,
            # Filtering is by variable name only, which misses secrets held inside
            # objects such as request models and outgoing mail.
            "stack_frame_variables": False,
        },
        # logger.error() creates a Sentry event only when asked for here.
        integrations=[LoggingIntegration(event_level=logging.ERROR, level=None)],
        **options,
    )


if sentry_sdk_available and settings.SENTRY_DSN:
    _init_sentry(settings.SENTRY_DSN, settings.TRACES_SAMPLE_RATE)


# The interactive API docs are a development aid. On deployed environments
# they would hand anyone the full route map, admin routes included.
def _docs_config(environment: str) -> dict:
    if environment == "development":
        return {}
    return {"docs_url": None, "redoc_url": None, "openapi_url": None}


app = FastAPI(**_docs_config(settings.ENVIRONMENT))
Base.metadata.create_all(bind=engine)
ensure_columns("users", {"token_version": "INTEGER NOT NULL DEFAULT 0"})
ensure_columns("ranking_entries", {"rank_label": "VARCHAR", "access": "VARCHAR"})
# create_all only creates the partial unique index below on fresh databases;
# this backfills it onto ones that predate it (see ensure_index's docstring).
ensure_index(
    "uq_pending_location_change",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_pending_location_change "
    "ON course_requests (submitted_by_user_id, request_type, course_id) "
    "WHERE status = 'pending'",
)
# Admin course map filters on upper(trim(state)) (see admin.course_points).
ensure_index(
    "ix_courses_state_norm",
    "CREATE INDEX IF NOT EXISTS ix_courses_state_norm ON courses (upper(trim(state)))",
)
Instrumentator().instrument(app).expose(app, endpoint="/metrics")

# --- Rate limiting ---
app.state.limiter = limiter
# slowapi types its handler for RateLimitExceeded only; Starlette's signature wants any Exception.
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)  # ty: ignore[invalid-argument-type]


# FastAPI's default 422 body puts a list of Pydantic error objects in
# `detail`. Several frontend components render `err.response.data.detail`
# directly as a string, which crashes React ("Objects are not valid as a
# React child") the moment any validated field actually fails validation.
@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    first = exc.errors()[0]
    field = ".".join(str(p) for p in first["loc"] if p != "body")
    message = f"{field}: {first['msg']}" if field else first["msg"]
    return JSONResponse(status_code=422, content={"detail": message})


# --- Security headers ---
# Set here rather than relying on the reverse proxy, so they apply
# consistently regardless of which NPM host config is deployed.
# style-src keeps 'unsafe-inline' for Leaflet, which positions map panes,
# tiles and markers with inline styles; cdn.jsdelivr.net serves Bootstrap's
# CSS (index.html). Remote images are map tiles: OSM for the street map,
# Esri World Imagery for the satellite layer (components/BaseLayers.jsx).
CSP = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com https://cdn.jsdelivr.net; "
    "font-src 'self' https://fonts.gstatic.com; "
    "img-src 'self' data: https://*.tile.openstreetmap.org https://tile.openstreetmap.org "
    "https://server.arcgisonline.com; "
    "connect-src 'self' https://nominatim.openstreetmap.org https://*.sentry.io; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "frame-ancestors 'none'"
)


# Pydantic's max_length only bounds the declared fields it validates —
# extra/unknown JSON fields aren't rejected by default, so a request can carry
# an arbitrarily large body alongside otherwise-valid data. Nothing else in
# the stack enforces a size limit (Uvicorn has none by default), so reject
# oversized requests here before they're parsed.
MAX_BODY_BYTES = 1 * 1024 * 1024


class _BodyTooLarge(Exception):
    pass


class BodySizeLimitMiddleware:
    """Reject request bodies over MAX_BODY_BYTES, counting bytes as they stream
    in so a chunked request (no Content-Length) cannot skip the limit."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        too_large = JSONResponse(status_code=413, content={"detail": "Request body too large."})
        declared = dict(scope["headers"]).get(b"content-length")
        if declared and declared.isdigit() and int(declared) > MAX_BODY_BYTES:
            await too_large(scope, receive, send)
            return

        received = 0
        exceeded = False
        response_started = False

        async def counting_receive():
            nonlocal received, exceeded
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > MAX_BODY_BYTES:
                    exceeded = True
                    raise _BodyTooLarge
            return message

        async def tracking_send(message):
            nonlocal response_started
            # FastAPI turns an error raised while reading the body into its own
            # 400; once the limit is hit, drop whatever the app answers with.
            if exceeded and not response_started:
                return
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, counting_receive, tracking_send)
        except _BodyTooLarge:
            if response_started:
                raise
        if exceeded and not response_started:
            await too_large(scope, receive, send)


app.add_middleware(BodySizeLimitMiddleware)


# Prometheus scrapes /metrics directly over the Docker network. Anything that
# arrives through the reverse proxy carries X-Forwarded-For (the proxy adds it
# and a client cannot remove it), so those requests are the public ones.
@app.middleware("http")
async def hide_public_metrics(request: Request, call_next):
    if request.url.path == "/metrics" and "x-forwarded-for" in request.headers:
        return JSONResponse(status_code=404, content={"detail": "Not Found"})
    return await call_next(request)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Content-Security-Policy"] = CSP
    response.headers["Strict-Transport-Security"] = "max-age=63072000; includeSubDomains; preload"
    return response


# --- CORS ---
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["Authorization", "Content-Type"],
)

# Added last so it's outermost: compresses the final body (map point payloads
# run to hundreds of KB) after the header middlewares above have run.
app.add_middleware(GZipMiddleware, minimum_size=1000)

# --- Static files ---
static_path = Path(settings.STATIC_FILES_DIR).resolve()
assets_path = static_path / "assets"

# Read once at startup rather than per-request: it's a static build artifact
# that doesn't change while the process is running, and reading it from disk
# inside an async route handler would block the event loop on every request.
_index_file = static_path / "index.html"
_INDEX_HTML = _index_file.read_text(encoding="utf-8") if _index_file.exists() else None


# --- Health check (outside /api/v1 intentionally) ---
@app.get("/healthy", status_code=200)
def health_check():
    return {"message": "I'm healthy"}


def _serve_spa_shell():
    if _INDEX_HTML is None:
        return {"detail": "Frontend not available"}
    response = HTMLResponse(_INDEX_HTML)
    response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    return response


# --- Root SPA handler ---
@app.get("/", include_in_schema=False)
async def serve_root_frontend():
    return _serve_spa_shell()


# --- API routers under /api/v1 ---
API_PREFIX = "/api/v1"
app.include_router(auth.router, prefix=API_PREFIX)
app.include_router(garmin_courses.router, prefix=API_PREFIX)
app.include_router(admin.router, prefix=API_PREFIX)
app.include_router(users.router, prefix=API_PREFIX)
app.include_router(user_courses.router, prefix=API_PREFIX)
app.include_router(map.router, prefix=API_PREFIX)
app.include_router(rankings.router, prefix=API_PREFIX)
app.include_router(password_reset.router, prefix=API_PREFIX)
app.include_router(course_requests.router, prefix=API_PREFIX)
# Must run after the routers are included: it only wires pagination params
# into routes that already exist on the app.
add_pagination(app)

# --- Static assets ---
if assets_path.exists() and assets_path.is_dir():
    app.mount("/assets", StaticFiles(directory=str(assets_path)), name="assets")


# --- SPA catch-all: serve index.html for any non-API path ---
@app.get("/{full_path:path}", include_in_schema=False)
async def serve_frontend(request: Request, full_path: str):
    if request.url.path.startswith(API_PREFIX + "/"):
        return JSONResponse(status_code=404, content={"detail": "Not Found"})
    return _serve_spa_shell()
