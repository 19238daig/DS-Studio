"""Reranker: wiring logic with a fake cross-encoder + optional real-model test."""
from unittest.mock import Mock, patch

import pytest

from src.config import Settings
from src.reranker import rerank


def _settings(tmp_path, model_path=''):
    return Settings(workspace=tmp_path, _env_file=None, api_key='sk-t',
                    reranker_model_path=model_path)


def test_rerank_disabled_without_model_path(tmp_path):
    candidates = [{'text': 'a'}, {'text': 'b'}]
    items, reranked = rerank(_settings(tmp_path), 'q', candidates)
    assert items is candidates and reranked is False


def test_rerank_reorders_by_cross_encoder_scores(tmp_path, monkeypatch):
    import src.reranker as module
    fake = Mock()
    fake.predict.return_value = [0.2, 0.9, 0.5]  # second candidate most relevant
    monkeypatch.setattr(module, 'get_reranker', lambda settings: fake)

    candidates = [{'text': '弱相关'}, {'text': '最相关'}, {'text': '较相关'}]
    items, reranked = rerank(_settings(tmp_path, model_path='x'), '查询', candidates, top_k=2)

    assert reranked is True
    assert [i['text'] for i in items] == ['最相关', '较相关']  # sorted by score, top_k applied
    fake.predict.assert_called_once_with([('查询', '弱相关'), ('查询', '最相关'), ('查询', '较相关')],
                                        batch_size=1, show_progress_bar=False)


def test_rerank_survives_model_load_failure(tmp_path, monkeypatch):
    import src.reranker as module
    monkeypatch.setattr(module, 'get_reranker', lambda settings: None)
    candidates = [{'text': 'a'}]
    items, reranked = rerank(_settings(tmp_path, model_path='x'), 'q', candidates)
    assert items is candidates and reranked is False


def test_rerank_preserves_hybrid_order_on_inference_failure(tmp_path, monkeypatch):
    import src.reranker as module
    fake=Mock(); fake.predict.side_effect=RuntimeError('synthetic allocation failure')
    monkeypatch.setattr(module,'get_reranker',lambda _:fake)
    candidates=[{'text':'a'},{'text':'b'}]
    items, applied=rerank(_settings(tmp_path,'x'),'q',candidates,top_k=1)
    assert items==candidates[:1] and not applied


@pytest.mark.skipif(
    not __import__('pathlib').Path(
        r'E:\RAG models\Reranker model\hub\models--BAAI--bge-reranker-v2-m3\snapshots').exists(),
    reason='local reranker snapshot not present')
def test_real_reranker_ranks_relevant_passage_first():
    # Keep native Torch/BLAS allocation and thread pools out of the long-lived
    # pytest process. This still loads the real configured model and scores
    # the real passages; a native child failure becomes a normal test failure.
    import os
    import subprocess
    import sys
    from src.config import ROOT
    code = """
from src.config import get_settings
from src.reranker import rerank
candidates = [
    {'text': '工作台支持导出 Excel 与 HTML 两种报告格式。'},
    {'text': '对账单缺失过账日期的记录在分组统计前需要先剔除，否则类别轴会出现空值。'},
    {'text': '报告的自定义文案未通过数值绑定校验时，会降级为默认模板。'},
]
items, applied = rerank(get_settings(), '过账日期缺失怎么处理？', candidates)
assert applied is True
assert items[0]['text'].startswith('对账单缺失过账日期')
print('Real reranker passage order verified')
"""
    env = dict(os.environ, OMP_NUM_THREADS='2', MKL_NUM_THREADS='2',
               TOKENIZERS_PARALLELISM='false', PYTHONIOENCODING='utf-8')
    result = subprocess.run([sys.executable, '-c', code], cwd=ROOT, env=env,
                            capture_output=True, timeout=180)
    assert result.returncode == 0, 'Real reranker child failed (exit %s): %s' % (
        result.returncode, result.stderr.decode('utf-8', errors='replace')[-2000:])
