from __future__ import annotations

import asyncio
import hmac
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from brotli_asgi import BrotliMiddleware
from fastapi import FastAPI, Request
from fastapi.exception_handlers import (
    http_exception_handler,
    request_validation_exception_handler,
)
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from sqlalchemy import text
from starlette.exceptions import HTTPException as StarletteHTTPException

from tripl.config import settings
from tripl.services.settings.app_settings_service import apply_startup_service_overrides

# Apply persisted Security/Storage/Observability overrides onto `settings` before
# anything reads them: the middleware stack, auth rate limiters, logging config
# and the /metrics route are all wired from `settings` at import time below, so
# this has to run first (a later apply would be ignored). This is what makes
# those overrides "take effect on the next deploy", as the settings UI states.
apply_startup_service_overrides()

from tripl import __version__, crypto, extensions, tenancy  # noqa: E402
from tripl.api.v1.router import router as v1_router  # noqa: E402
from tripl.api_docs import install_pages as install_api_docs_pages  # noqa: E402
from tripl.context import bound_request_id  # noqa: E402
from tripl.database import engine  # noqa: E402
from tripl.logging_config import configure_logging  # noqa: E402
from tripl.middleware import (  # noqa: E402
    RequestIDMiddleware,
    SecurityHeadersMiddleware,
    StaticCacheMiddleware,
)
from tripl.middleware.app_path import app_path  # noqa: E402
from tripl.middleware.body_limit import BodyLimitMiddleware  # noqa: E402
from tripl.middleware.nul_path import NulPathMiddleware  # noqa: E402
from tripl.middleware.org_path_rewrite import OrgPathRewriteMiddleware  # noqa: E402
from tripl.middleware.request_id import request_id_from_scope  # noqa: E402
from tripl.middleware.security_headers import build_security_headers  # noqa: E402
from tripl.observability.metrics import render_metrics  # noqa: E402
from tripl.services.settings import telemetry_service  # noqa: E402

# Configure logging now (after overrides are applied) so every log line — including
# those emitted while building the app and importing routers, before the async
# lifespan runs — uses the structured handler and the effective log level.
# configure_logging() is idempotent, so the call in the lifespan below simply
# re-applies the current settings.
configure_logging()

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Startup: re-apply logging config, fail fast on misconfigured production deploys."""
    configure_logging()
    settings.assert_production_ready()
    # Prove the active cipher usable now rather than at the first secret read:
    # the default cipher checks ENCRYPTION_KEY outside debug; an extension's
    # cipher runs its own check (a key management service, say).
    crypto.check_cipher()
    telemetry_service.log_startup_notice()
    logger.info(
        "tripl starting",
        extra={
            "debug": settings.debug,
            "cors_origins": settings.cors_origins(),
            "rate_limit": settings.rate_limit_enabled,
        },
    )
    yield


# One entry per tag the v1 routers use (see api/v1/*.py), which
# test_prelaunch_accounts_security pins in both directions. Drives the grouping
# and short blurbs in the generated OpenAPI docs.
_OPENAPI_TAGS = [
    {"name": "auth", "description": "Login, registration, logout, and current-user lookup."},
    {"name": "users", "description": "User administration and role management."},
    {
        "name": "organizations",
        "description": "Organizations: their members, groups, settings and ownership.",
    },
    {"name": "project-members", "description": "Who belongs to a project, and in which role."},
    {"name": "projects", "description": "Projects (tracking plans) and their lifecycle."},
    {"name": "events", "description": "Tracked events within a project's plan."},
    {"name": "event-types", "description": "Event type definitions and metadata."},
    {"name": "event-type-owners", "description": "Ownership assignments for event types."},
    {"name": "plan-import", "description": "Importing a tracking plan from a CSV file."},
    {"name": "fields", "description": "Field definitions attached to event types."},
    {"name": "meta-fields", "description": "Project-wide meta/context fields."},
    {
        "name": "properties",
        "description": "Event properties: typed, documented values referenced by the plan"
        " (`${name}`), with per-event lists and drift.",
    },
    {"name": "relations", "description": "Relationships between plan entities."},
    {"name": "scans", "description": "Scan configs and warehouse scan/preview jobs."},
    {
        "name": "metrics",
        "description": "Computed event metrics, anomaly signals and release analytics.",
    },
    {
        "name": "metrics-catalog",
        "description": "Metric definitions: create, preview, collect, and read their series.",
    },
    {"name": "fact-tables", "description": "Warehouse tables that metric definitions read from."},
    {
        "name": "planned-events",
        "description": "Windows in which anomalies are expected, so they are not alerted.",
    },
    {"name": "reconciliation", "description": "Plan-vs-warehouse reconciliation runs."},
    {"name": "plan-branches", "description": "Working branches of a tracking plan."},
    {
        "name": "branch-settings",
        "description": "A project's review rules for merging plan branches.",
    },
    {
        "name": "dependencies",
        "description": "What depends on a plan entity, and what a planned change affects.",
    },
    {
        "name": "releases",
        "description": "Which app version a branch ships in, and how that release is doing.",
    },
    {"name": "plan-revisions", "description": "Committed plan revisions and history."},
    {
        "name": "plan-validation",
        "description": "Check tracking calls or captured payloads against the plan (tripl check).",
    },
    {
        "name": "check-runs",
        "description": (
            "Uploaded tripl check runs: the history, and where the code sends each event."
        ),
    },
    {
        "name": "plan-export",
        "description": "Export the plan as JSON Schema or as a model for tripl codegen.",
    },
    {"name": "chart-annotations", "description": "Annotations overlaid on metric charts."},
    {"name": "anomaly-settings", "description": "Per-project anomaly detection settings."},
    {"name": "alerting", "description": "Alert rules and delivery destinations."},
    {
        "name": "notifications",
        "description": "Your notification center and delivery preferences, and watching"
        " plan entities.",
    },
    {"name": "health", "description": "Event health scores from the latest scans."},
    {
        "name": "lifecycle",
        "description": "Deprecated and sunset events that are still sent, and event migrations.",
    },
    {"name": "duplicates", "description": "Likely duplicate events, and event naming lint."},
    {
        "name": "tracker-config",
        "description": "A project's issue tracker (Jira or Linear) for implementation tickets.",
    },
    {
        "name": "implementation-tickets",
        "description": "Tracker tickets that follow the implementation of planned events.",
    },
    {"name": "data-sources", "description": "Warehouse/data-source connections and secrets."},
    {"name": "event-photos", "description": "Photo attachments for events."},
    {"name": "event-comments", "description": "Comments on events, and the actions they carry."},
    {
        "name": "docs",
        "description": "Docs catalog: Markdown notes for people and AI agents, kept per project"
        " or per organization.",
    },
    {"name": "search", "description": "Hybrid lexical/semantic search over plan content."},
    {"name": "ai", "description": "AI-assisted descriptions and Q&A."},
    {"name": "activity", "description": "Recent activity feed."},
    {"name": "audit", "description": "Audit log of mutating actions."},
    {"name": "api-keys", "description": "Personal API keys for programmatic access."},
    {"name": "settings", "description": "Instance-level application settings."},
    {
        "name": "platform",
        "description": "Operator settings for platform admins, and the usage telemetry status.",
    },
    {"name": "project-templates", "description": "Starter plans a new project can be made from."},
]

# Omit ``servers=`` so OpenAPI defaults to "/" on the fetched origin: works across
# public, internal, and localhost origins and keeps the served spec identical to
# backend/openapi.json (pinned by test_openapi_contract). FastAPI's /docs and
# /redoc are off because their CDN/inline scripts violate the SPA CSP;
# tripl.api_docs serves both locally instead.
app = FastAPI(
    title="tripl",
    version=__version__,
    description=(
        "Analytics tracking plan service. Authenticate with an API key in"
        " `Authorization: Bearer tk_...`. Guide: https://docs.tripl.io/integrate/agent-api-guide"
    ),
    lifespan=lifespan,
    openapi_tags=_OPENAPI_TAGS,
    docs_url=None,
    redoc_url=None,
)
install_api_docs_pages(app)

# Opt-in OpenTelemetry tracing — gated on OTEL_EXPORTER_OTLP_ENDPOINT env;
# graceful no-op when the env is empty or the otel packages aren't installed.
from tripl.observability.tracing import setup_api_tracing  # noqa: E402

setup_api_tracing(app)

# Last add_middleware call is outermost: CORS, NulPath, OrgRewrite, BodyLimit,
# Brotli, RequestID, StaticCache, SecurityHeaders. Unhandled 500s bypass this
# stack (see unhandled_exception_handler).
# SecurityHeaders wraps router responses (not preflights or early 413s).
if settings.security_headers_enabled:
    app.add_middleware(SecurityHeadersMiddleware)
# Cache-Control for SPA assets so browsers do not serve stale index.html after
# deploys. No-op unless serve_frontend is true.
app.add_middleware(StaticCacheMiddleware)
app.add_middleware(RequestIDMiddleware)
# Compress responses >= 1 KB; exclude SSE stream to avoid chunk buffering.
app.add_middleware(
    BrotliMiddleware,
    quality=4,
    minimum_size=1024,
    # Searched in the raw ASGI path, which may start with a ``root_path`` prefix.
    excluded_handlers=[r"/api/v1/projects/[^/]+/events/stream$"],
)
app.add_middleware(BodyLimitMiddleware)
# Outside BodyLimit and Brotli so both match on the rewritten path.
app.add_middleware(OrgPathRewriteMiddleware)
# Reject NUL bytes in paths early (404) before any route or PostgreSQL query.
app.add_middleware(NulPathMiddleware)

_cors_origins = settings.cors_origins()
# Outermost so preflights skip inner middleware. Browsers reject credentials
# with "*", so disable credentials when wildcard is active.
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials="*" not in _cors_origins,
    allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", settings.request_id_header],
    expose_headers=[settings.request_id_header],
    max_age=600,
)

app.include_router(v1_router)
# Extensions add what lives beside ``/api/v1`` (SCIM's ``/scim/v2/{org}``) and
# their exception handlers. Before the SPA below.
for _extension in extensions.extensions():
    _extension.install_app(app)
# DEPLOYMENT_MODE=hosted needs an extension's multi-tenant policy.
tenancy.check_deployment_mode()


# Serve the built SPA as low-priority fallback routes after API, /health,
# /metrics, and /docs. ``fallback="index.html"`` applies only to text/html
# navigation requests (XHR/missing assets get 404). StaticCacheMiddleware serves
# precompressed .br/.gz assets so BrotliMiddleware skips them. Off in dev.
if settings.serve_frontend and settings.frontend_dist_dir:
    app.frontend("/", directory=settings.frontend_dist_dir, fallback="index.html")


@app.exception_handler(extensions.GateRefused)
async def gate_refused_handler(request: Request, exc: extensions.GateRefused) -> JSONResponse:
    """Return an extension gate's refusal detail and extra fields (such as ``sso_start``)."""
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail, **exc.extra})


@app.exception_handler(StarletteHTTPException)
async def http_error_handler(request: Request, exc: StarletteHTTPException) -> Response:
    """FastAPI's own answer, unless an extension owns the path and its error format.

    SCIM (``/scim/v2/``) answers in RFC 7644 §3.12: that covers what the router
    itself raises for its paths (a method the path does not serve) and any
    ``HTTPException`` a shared dependency raises.
    """
    own = extensions.error_response(
        app_path(request.scope), "http", exc.status_code, str(exc.detail), dict(exc.headers or {})
    )
    if own is not None:
        return own
    return await http_exception_handler(request, exc)


@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, exc: RequestValidationError) -> Response:
    """FastAPI's 422, unless an extension owns the path (SCIM: a 400 ``invalidSyntax``)."""
    own = extensions.error_response(
        app_path(request.scope), "validation", 400, "The request is not valid"
    )
    if own is not None:
        return own
    return await request_validation_exception_handler(request, exc)


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Log unhandled exceptions with request id and return a generic 500.

    Runs from Starlette's ``ServerErrorMiddleware`` outside all app middleware,
    so the 500 bypasses ``RequestIDMiddleware`` and ``SecurityHeadersMiddleware``.
    Recovers the request id from ASGI scope and attaches security headers here.
    """
    request_id = request_id_from_scope(request.scope)
    log_id = request_id or "-"
    with bound_request_id(log_id):
        logger.exception(
            "unhandled exception",
            extra={"method": request.method, "path": request.url.path},
        )
    headers = build_security_headers()
    if settings.security_headers_enabled and app_path(request.scope).startswith("/api/"):
        # Same rule as SecurityHeadersMiddleware, which this 500 bypasses.
        headers["cache-control"] = "no-store"
    if request_id is not None:
        # Omitted rather than sent as "-" when unknown (an exception from a
        # middleware layered outside RequestIDMiddleware): log shippers index on
        # this header, and a placeholder would collapse unrelated requests onto
        # one id — worse than an absent header.
        headers[settings.request_id_header] = request_id
    return JSONResponse(
        status_code=500,
        content={"detail": "Internal server error", "request_id": log_id},
        headers=headers,
    )


@app.get("/health", include_in_schema=False)
async def health() -> JSONResponse:
    """Liveness + DB-reachability probe. Returns 503 if the DB is unreachable."""
    try:
        async with asyncio.timeout(1.0):
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
    except Exception:  # any DB failure should down the probe
        # Log the underlying error server-side, but return a generic body: the
        # /health probe is unauthenticated and the exception text can leak the
        # DSN, driver, and host details.
        logger.exception("health check: database unreachable")
        return JSONResponse(
            status_code=503,
            content={"status": "error", "component": "database"},
        )
    # The version is already public through the unauthenticated OpenAPI
    # document's `info.version`; repeating it here lets `tripl doctor
    # --support-report` name the server version from the probe it makes anyway,
    # instead of downloading a 2 MB spec for one string. Nothing else is added:
    # this endpoint is unauthenticated.
    return JSONResponse(content={"status": "ok", "version": __version__})


if settings.prometheus_metrics_enabled:

    @app.get("/metrics", include_in_schema=False)
    async def metrics_endpoint(request: Request) -> Response:
        expected = settings.prometheus_metrics_token
        if expected:
            scheme, _, supplied = request.headers.get("authorization", "").partition(" ")
            # Compared as bytes: compare_digest rejects non-ASCII str.
            if scheme.lower() != "bearer" or not hmac.compare_digest(
                supplied.strip().encode(), expected.encode()
            ):
                return Response(
                    status_code=401,
                    content="unauthorized",
                    headers={"WWW-Authenticate": "Bearer"},
                )
        body, content_type = render_metrics()
        return Response(content=body, media_type=content_type)
