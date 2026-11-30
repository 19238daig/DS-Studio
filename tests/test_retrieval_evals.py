"""Retrieval quality gates: recall@k / MRR / nDCG over a labeled fixture KB.

Runs the real two-stage pipeline (hybrid vector+keyword retrieval, reranker
disabled by empty path) with the deterministic local embedder so CI gets
reproducible scores. Thresholds are regression gates - tighten as retrieval
improves, never loosen to make a broken pipeline pass.
"""
import pytest

from src.backends import KnowledgeService
from src.config import Settings
from src.retrieval_evals import aggregate, evaluate_cases, load_cases, render_report
from src.storage import Store

LOGISTICS = """# 供应链运营手册

库存周转率按季度统计，口径为销货成本除以平均库存余额。管理层要求整体周转率不低于每年 4 次，低于该水平时需要提交滞销库存处置方案。

海外件供应商交付周期最长达到 45 天，主要风险是海运舱位波动和目的地清关延误，建议对海外件维持 8 周安全库存。国内件供应商交付周期一般为 7 到 12 天。

运输成本占营收的比重控制在 6% 以内。整车运输按里程计价，零担运输按重量与体积择大计费。
"""

QUALITY = """# 质量管理规范

2026 年上半年售后统计显示，尺码不符占退货原因的 42%，质量问题占 23%，其余为七天无理由。尺码问题的改善重点是详情页尺码表与国际码对照。

入库前抽检比例 5%，按 GB/T 2828.1 正常检验水平 II 执行。质检不合格的批次整批退回供应商，并记入供应商季度考核。

客诉响应时限为 24 小时，复杂客诉升级到质量工程师处理。
"""

FORECAST = """# 销售预测实践

业务采用滚动 4 周的需求预测，模型为移动平均与季节性指数组合，节假日前叠加运营人工修正系数。

第四季度为传统旺季，11 月大促单月销售额可达全年 18%，需要在 9 月底前完成旺季备货。6 月和 7 月为淡季，历史环比下滑约 12%。

新品类上市首月预测偏差较大，允许 30% 的误差带，第二个月起按实际动销滚动校准。
"""

CASES_PATH = 'tests/evals/retrieval_cases.json'


@pytest.fixture
def retriever(tmp_path):
    settings = Settings(workspace=tmp_path, _env_file=None, embedding_backend='local')
    store = Store(settings)
    for name, text in {'supply_chain.md': LOGISTICS, 'quality.md': QUALITY, 'forecast.md': FORECAST}.items():
        (store.root / 'KB' / name).write_text(text, encoding='utf-8')
    store.refresh_kb()
    session_id = store.new_session()['session_id']
    service = KnowledgeService(store)
    return lambda query, k: service.semantic_search(session_id, query, limit=k)


def test_labeled_cases_meet_quality_gate(retriever):
    results = evaluate_cases(load_cases(CASES_PATH), retriever)
    totals = aggregate(results)
    print(render_report(results))
    assert totals['cases'] == 6
    assert totals['mean_recall'] >= 0.9, f"recall regression: {totals}"
    assert totals['mean_mrr'] >= 0.8, f"MRR regression: {totals}"
    assert totals['mean_ndcg'] >= 0.6, f"nDCG regression: {totals}"
    assert totals['cases_with_hit'] == 6, f"cases without any hit: {totals}"


def test_metrics_are_zero_without_relevant_chunks(retriever):
    case = {'id': 'miss', 'query': '量子计算实验装置的校准规范', 'expect_texts': ['不存在的文本片段'], 'k': 3}
    result = evaluate_cases([case], retriever)[0]
    assert result['recall'] == 0 and result['mrr'] == 0 and result['ndcg'] == 0


def _ollama_reachable() -> bool:
    from urllib.request import urlopen
    try:
        with urlopen('http://localhost:11434/api/version', timeout=1.5):
            return True
    except Exception:
        return False


@pytest.mark.skipif(not _ollama_reachable(), reason='local Ollama/bge-m3 not running')
def test_labeled_cases_meet_stronger_gate_with_bge_m3(tmp_path):
    """Same gate with the production embedder (bge-m3 via Ollama) when available."""
    settings = Settings(workspace=tmp_path, _env_file=None, embedding_backend='auto')
    store = Store(settings)
    for name, text in {'supply_chain.md': LOGISTICS, 'quality.md': QUALITY, 'forecast.md': FORECAST}.items():
        (store.root / 'KB' / name).write_text(text, encoding='utf-8')
    store.refresh_kb()
    session_id = store.new_session()['session_id']
    service = KnowledgeService(store)
    retriever = lambda query, k: service.semantic_search(session_id, query, limit=k)
    results = evaluate_cases(load_cases(CASES_PATH), retriever)
    totals = aggregate(results)
    print(render_report(results))
    assert totals['mean_recall'] >= 0.9, f"recall regression: {totals}"
    assert totals['mean_mrr'] >= 0.8, f"MRR regression: {totals}"
