"""Multi-provider fallback + pricing cost accounting tests (no live calls)."""
import json

from src.config import Settings
from src.llm import FallbackModel
from src.pricing import estimate_cost, load_prices
from src.telemetry import summarize_task


class FakeChat:
    def __init__(self, name, fail=False):
        self.model_name = name
        self.fail = fail
        self.calls = 0

    def invoke(self, *a, **k):
        self.calls += 1
        if self.fail:
            raise TimeoutError('connection error: timed out')
        return f'ok-{self.model_name}'

    def bind_tools(self, tools, **kwargs):
        return FakeChat(self.model_name, self.fail)


def test_fallback_switches_on_transient_error():
    model = FallbackModel([FakeChat('primary', fail=True), FakeChat('backup')])
    assert model.invoke('hi') == 'ok-backup'
    assert model.providers[1].calls == 1


def test_fallback_preserves_primary_model_name():
    model = FallbackModel([FakeChat('deepseek-v4.1-flash'), FakeChat('backup')])
    assert model.model_name == 'deepseek-v4.1-flash'


def test_non_transient_error_does_not_failover():
    class Boom(FakeChat):
        def invoke(self, *a, **k):
            raise ValueError('invalid api key for all providers')

    model = FallbackModel([Boom('primary'), FakeChat('backup')])
    try:
        model.invoke('hi')
        assert False, 'should raise'
    except ValueError:
        pass
    assert model.providers[1].calls == 0


def test_bind_tools_rebuilds_fallback():
    model = FallbackModel([FakeChat('a'), FakeChat('b')])
    bound = model.bind_tools([])
    assert isinstance(bound, FallbackModel) and len(bound.providers) == 2


def test_pricing_estimate_and_overrides():
    settings = Settings(workspace='.', _env_file=None)
    settings.pricing_overrides = json.dumps({'custom-model': [1.0, 2.0]})
    assert estimate_cost(settings, 'custom-model', 500_000, 500_000) == 1.5
    # unregistered model => zero, never fabricated
    assert estimate_cost(settings, 'unknown-model', 1_000_000, 1_000_000) is None


def _usage(role, model, call_id, input_tokens, output_tokens):
    return dict(type='model_usage', role=role, model=model, call_id=call_id,
                usage=dict(input_tokens=input_tokens, output_tokens=output_tokens, total_tokens=input_tokens + output_tokens))


def test_telemetry_cost_by_model():
    settings = Settings(workspace='.', _env_file=None)
    settings.pricing_overrides = json.dumps({'deepseek-v4.1-flash': [1.0, 2.0]})
    events = [_usage('main', 'deepseek-v4.1-flash', 'c1', 1_000_000, 1_000_000),
              _usage('analyst', 'unknown-model', 'c2', 500_000, 500_000)]
    task = dict(status='succeeded', created_at='2026-11-02T00:00:00Z',
                finished_at='2026-11-02T00:01:00Z', spec={'request': 'x'})
    summary = summarize_task(task, events, settings=settings)
    assert summary['cost_status'] == 'partial'
    assert summary['cost_by_model']['deepseek-v4.1-flash'] == 3.0  # 1M*1 + 1M*2
    assert summary['cost_usd'] == 3.0  # unknown-model contributes 0


def test_load_prices_ignores_malformed_overrides():
    settings = Settings(workspace='.', _env_file=None)
    settings.pricing_overrides = 'not-json'
    assert load_prices(settings) == {}
