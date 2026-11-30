"""Optional OpenTelemetry export mirroring the local performance spans.

Set OTEL_ENDPOINT (Settings.otel_endpoint) or the standard
OTEL_EXPORTER_OTLP_ENDPOINT env var to enable; when unset, every call is a
no-op with zero overhead. Only allowlisted structural fields become span
attributes - prompts, credentials and data payloads are never exported.

Each task subprocess creates its own tracer provider, so one task equals one
trace: task.execute -> task.dispatch -> agent/tool/retrieval spans, exported
over OTLP/HTTP to any compatible backend (Langfuse, Jaeger, OTLP collector).
"""
from __future__ import annotations

import threading
from contextlib import contextmanager

_LOCK = threading.Lock()
_TRACER = None
_PROVIDER = None
_CONFIGURED_ENDPOINT = None
request_context = __import__('contextvars').ContextVar('ds_request_trace', default={})
_DISABLED = object()  # sentinel: configure() ran and tracing is off


def _endpoint(settings) -> str:
    import os
    return (getattr(settings, 'otel_endpoint', '') or
            os.environ.get('OTEL_EXPORTER_OTLP_ENDPOINT', '')).strip()


def configure(settings) -> bool:
    """Idempotent tracer setup. Returns True when export is active."""
    global _TRACER, _PROVIDER, _CONFIGURED_ENDPOINT
    endpoint = _endpoint(settings)
    if _CONFIGURED_ENDPOINT != endpoint:
        shutdown()
        _CONFIGURED_ENDPOINT = endpoint
    if _TRACER is _DISABLED:
        return False
    if _TRACER is not None:
        return True
    with _LOCK:
        if _TRACER is _DISABLED:
            return False
        if _TRACER is not None:
            return True
        endpoint = _endpoint(settings)
        if not endpoint:
            _TRACER = _DISABLED
            return False
        try:
            from opentelemetry import trace
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
            from opentelemetry.sdk.resources import Resource
            from opentelemetry.sdk.trace import TracerProvider
            from opentelemetry.sdk.trace.export import BatchSpanProcessor
        except ImportError:
            _TRACER = _DISABLED
            return False
        resource = Resource.create({'service.name': getattr(settings, 'otel_service_name', 'ds-studio')})
        provider = TracerProvider(resource=resource)
        target = endpoint if endpoint.rstrip('/').endswith('/v1/traces') else endpoint.rstrip('/') + '/v1/traces'
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=target, timeout=5)))
        _PROVIDER = provider
        _TRACER = provider.get_tracer('ds-studio')
        return True


class _SpanHandle:
    """Thin wrapper so callers attach fields without importing OTel."""

    def __init__(self, span):
        self._span = span

    def set(self, **attributes):
        if self._span is None:
            return
        for key, value in attributes.items():
            if value is not None and isinstance(value, (str, int, float, bool)):
                self._span.set_attribute(f'ds.{key}', value)

    @property
    def trace_id(self):
        return format(self._span.get_span_context().trace_id, '032x') if self._span else None


@contextmanager
def current_span(settings, name: str, *, attributes: dict | None = None, carrier=None):
    """Mirror one performance span as an OTel span with exception status."""
    if not configure(settings):
        yield _SpanHandle(None)
        return
    from opentelemetry.trace import Status, StatusCode
    from opentelemetry.propagate import extract
    context = extract(carrier) if carrier else None
    with _TRACER.start_as_current_span(name, context=context) as span:
        handle = _SpanHandle(span)
        if attributes:
            handle.set(**attributes)
        try:
            yield handle
        except BaseException:
            span.set_status(Status(StatusCode.ERROR))
            raise
        else:
            span.set_status(Status(StatusCode.OK))


def shutdown():
    """Flush pending spans; safe to call repeatedly (atexit/test teardown)."""
    global _TRACER, _PROVIDER, _CONFIGURED_ENDPOINT
    if _PROVIDER is not None:
        _PROVIDER.force_flush(timeout_millis=3000)
        _PROVIDER.shutdown()
    _PROVIDER = None
    _CONFIGURED_ENDPOINT = None
    _TRACER = None


def provider():
    return _PROVIDER


def flush():
    if _PROVIDER is not None:
        _PROVIDER.force_flush(timeout_millis=3000)


__import__('atexit').register(shutdown)
