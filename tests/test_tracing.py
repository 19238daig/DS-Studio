"""OTel tracing tests: disabled no-op path and in-memory exported span tree."""
import pytest

from src import tracing
from src.config import Settings


@pytest.fixture(autouse=True)
def reset_tracing():
    yield
    tracing.shutdown()


def test_disabled_by_default(tmp_path):
    settings = Settings(workspace=tmp_path, _env_file=None)
    with tracing.current_span(settings, 'noop', attributes={'task_id': 't1'}) as handle:
        handle.set(duration_seconds=1.0)  # must not raise on the no-op handle
    assert tracing.configure(settings) is False


def test_spans_form_tree_when_enabled(tmp_path, monkeypatch):
    monkeypatch.setenv('OTEL_EXPORTER_OTLP_ENDPOINT', 'http://127.0.0.1:4318')
    settings = Settings(workspace=tmp_path, _env_file=None)
    assert tracing.configure(settings) is True
    from opentelemetry import trace
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    exporter = InMemorySpanExporter()
    tracing.provider().add_span_processor(SimpleSpanProcessor(exporter))

    with tracing.current_span(settings, 'parent', attributes={'task_id': 't1', 'role': 'main'}):
        with tracing.current_span(settings, 'child'):
            pass

    spans = exporter.get_finished_spans()
    names = {s.name for s in spans}
    assert {'parent', 'child'} <= names
    parent = next(s for s in spans if s.name == 'parent')
    child = next(s for s in spans if s.name == 'child')
    assert child.parent.span_id == parent.context.span_id, 'child span must nest under parent'
    assert child.context.trace_id == parent.context.trace_id
    assert parent.attributes['ds.task_id'] == 't1' and parent.attributes['ds.role'] == 'main'


def test_exception_marks_error_status(tmp_path, monkeypatch):
    monkeypatch.setenv('OTEL_EXPORTER_OTLP_ENDPOINT', 'http://127.0.0.1:4318')
    settings = Settings(workspace=tmp_path, _env_file=None)
    tracing.configure(settings)
    from opentelemetry import trace
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    exporter = InMemorySpanExporter()
    tracing.provider().add_span_processor(SimpleSpanProcessor(exporter))

    with pytest.raises(RuntimeError):
        with tracing.current_span(settings, 'failing'):
            raise RuntimeError('boom')

    from opentelemetry.trace import StatusCode
    span = next(s for s in exporter.get_finished_spans() if s.name == 'failing')
    assert span.status.status_code == StatusCode.ERROR
