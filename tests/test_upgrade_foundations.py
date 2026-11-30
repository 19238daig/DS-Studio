"""Regression contracts for issues reproduced by the architecture audit."""
import asyncio
import json

import pytest
from langchain_openai import ChatOpenAI
from deepagents import create_deep_agent
from src.llm import FallbackModel
from src.vector_index import VectorIndex
from src.retrieval_evals import evaluate_case
from src.secrets_text import redact_text
from src.config import Settings


def test_namespace_and_incremental_embedding(tmp_path):
    calls = []
    def embed(text):
        calls.append(text)
        return [1., 0., 0., 0.]
    with VectorIndex(tmp_path / 'v.sqlite', ('test', 4, embed)) as index:
        index.upsert('a', 'same', 'alpha')
        index.upsert('b', 'same', 'beta')
        index.upsert('a', 'same', 'alpha')
        assert len(calls) == 2
        assert index.search('a', 'alpha')[0][:2] == ('same', 'alpha')
        index.remove('a', 'same')
        assert index.search('b', 'beta')[0][:2] == ('same', 'beta')


def test_native_deepagents_accepts_fallback():
    model = ChatOpenAI(model='offline', api_key='offline', base_url='http://127.0.0.1:1')
    assert create_deep_agent(model=FallbackModel([model])) is not None


class Provider:
    def __init__(self, fail=False, partial=False):
        self.fail, self.partial = fail, partial
    async def ainvoke(self, *a, **kw):
        if self.fail:
            raise TimeoutError('timed out')
        return 'backup'
    def stream(self, *a, **kw):
        if self.partial:
            yield 'partial'
        if self.fail:
            raise TimeoutError('timed out')
        yield 'backup'
    async def astream(self, *a, **kw):
        for value in self.stream():
            yield value


def test_async_and_stream_fallback_and_partial_protection():
    model = FallbackModel([Provider(True), Provider()])
    assert asyncio.run(model.ainvoke('q')) == 'backup'
    assert list(model.stream('q')) == ['backup']
    async def collect():
        return [x async for x in model.astream('q')]
    assert asyncio.run(collect()) == ['backup']
    stream = FallbackModel([Provider(True, True), Provider()]).stream('q')
    assert next(stream) == 'partial'
    with pytest.raises(TimeoutError):
        next(stream)


def test_duplicate_retrieval_cannot_inflate_score():
    case = dict(id='duplicate', query='q', k=2, expect_texts=['fact'])
    score = evaluate_case(case, lambda *a: [{'text': 'fact'}] * 5)
    assert score['retrieved'] == 2 and score['ndcg'] == 1


def test_nested_fallback_secrets_redacted(tmp_path):
    settings = Settings(workspace=tmp_path, _env_file=None,
                        llm_fallbacks=json.dumps([dict(base_url='http://offline', api_key='private-token')]))
    assert 'private-token' not in redact_text('private-token', settings)
