"""OpenTelemetry tracing setup — inactive until an OTLP endpoint is configured.

Toggle by setting ``OTEL_EXPORTER_OTLP_ENDPOINT`` (env) to an OTLP collector.
If empty, the setup helpers return without loading tracing packages. The
production images install the ``otel`` dependency extra. Missing packages in
a custom image are logged and leave the app running without traces.

Spans are emitted from:
 - FastAPI requests   (HTTP routing, errors, latency)
 - SQLAlchemy queries (DB statement timing)
 - Worker tasks       (manual task spans + W3C traceparent propagation)
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit, urlunsplit

from tripl.config import settings

if TYPE_CHECKING:
    from fastapi import FastAPI

logger = logging.getLogger(__name__)


def _tracing_enabled() -> bool:
    return bool(settings.otel_exporter_otlp_endpoint)


def _trace_export_endpoint(configured_url: str) -> str:
    """Use the OTLP/HTTP trace path for a collector base URL."""
    parsed = urlsplit(configured_url)
    if parsed.path.strip("/"):
        return configured_url
    return urlunsplit((parsed.scheme, parsed.netloc, "/v1/traces", parsed.query, parsed.fragment))


def _build_tracer_provider() -> Any:  # pragma: no cover — exercised at runtime only
    """Construct the global TracerProvider with the OTLP exporter.

    Imports happen inside the function so app boot doesn't pay for them when
    tracing is off or the packages aren't installed.
    """
    from opentelemetry import trace
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
        OTLPSpanExporter,
    )
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    provider = TracerProvider(
        resource=Resource.create({"service.name": settings.otel_service_name})
    )
    provider.add_span_processor(
        BatchSpanProcessor(
            OTLPSpanExporter(endpoint=_trace_export_endpoint(settings.otel_exporter_otlp_endpoint))
        )
    )
    trace.set_tracer_provider(provider)
    return provider


def _bind_request_id(span: Any, _scope: Any) -> None:  # pragma: no cover — hook
    """Bind the per-request id onto the server span so trace_id ⇆ request_id correlate.

    Runs as the FastAPI server-request hook once the span is created. Reads the
    id from the request_id contextvar (set by RequestIDMiddleware from the
    ``X-Request-ID`` header). No-op when there's no id or no recording span.
    """
    from tripl.middleware.request_id import current_request_id

    request_id = current_request_id()
    if request_id and span is not None and span.is_recording():
        span.set_attribute("request.id", request_id)


def setup_api_tracing(app: FastAPI) -> bool:
    """Wire FastAPI + SQLAlchemy instrumentation. Returns True if attached."""
    if not _tracing_enabled():
        return False
    try:
        _build_tracer_provider()
        from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
        from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor

        from tripl.database import engine

        FastAPIInstrumentor.instrument_app(app, server_request_hook=_bind_request_id)
        SQLAlchemyInstrumentor().instrument(engine=engine.sync_engine)
    except ImportError as exc:
        logger.warning(
            "OTEL endpoint set but instrumentation packages missing: %s — tracing disabled",
            exc,
        )
        return False
    except Exception:
        logger.exception("Failed to attach API OpenTelemetry instrumentation")
        return False
    logger.info("OpenTelemetry tracing attached to FastAPI + SQLAlchemy")
    return True


def setup_worker_tracing() -> bool:
    """Initialise the OTLP tracer provider for worker task spans."""
    if not _tracing_enabled():
        return False
    try:
        _build_tracer_provider()
    except ImportError as exc:
        logger.warning(
            "OTEL endpoint set but tracing packages missing: %s — tracing disabled",
            exc,
        )
        return False
    except Exception:
        logger.exception("Failed to initialise worker OpenTelemetry tracing")
        return False
    logger.info("OpenTelemetry tracing initialised for background worker")
    return True
