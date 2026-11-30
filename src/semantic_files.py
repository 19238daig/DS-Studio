"""The wine pilot uses a file binding and a different business grain from Olist."""
from decimal import Decimal, InvalidOperation
from functools import lru_cache
import json
import re

from src.data import DataService
from src.schemas import AnalysisResult
from src.semantic_catalog import DIRECTORY, digest
from src.storage import StoreError


@lru_cache(maxsize=1)
def wine_bundle():
    return json.loads((DIRECTORY / 'wine-v1.json').read_text(encoding='utf8'))


def wine_question(request):
    text = re.sub(r'[\s。！!？?，,]', '', request.casefold())
    text = re.sub(r'^(?:请问|请|帮我|查询|计算)+', '', text)
    text = re.sub(r'(?:只给|仅返回)(?:最终)?(?:结论|结果|答案)$', '', text)
    matched = re.fullmatch(r'(白葡萄酒|红葡萄酒)(?:的)?平均ph(?:值)?(?:为多少|是多少|多少)?', text)
    return matched[1] if matched else None


def wine_scalar_binding(task, store):
    if (len(task.file_ids) != 1 or task.database_source_ids or task.analysis_ids or task.expected_outputs
            or (task.parent_task_id and not task.constraints.get('source_choice'))
            or task.constraints.get('report_revision')):
        return None
    label = wine_question(task.request)
    if not label:
        return None
    bundle = wine_bundle()
    dataset = store.get_file(task.file_ids[0], task.session_id)
    if dataset['source'] != 'kb' or dataset['name'] != bundle['bindings'][label]:
        return None
    return label, dataset


def run_wine_scalar(task, store, event, cancel_check, binding):
    label, dataset = binding
    bundle = wine_bundle()
    metric = bundle['metric']
    event('agent_assigned', '按葡萄酒样本口径计算平均 pH', role='main', target='analyst')
    data = DataService(store)
    frame = data.read_table(dataset['file_id'], task.session_id)
    if list(frame.columns).count(metric['column']) != 1:
        raise StoreError('葡萄酒数据缺少唯一的 pH 列。', 422, 'semantic_wine_mapping')
    try:
        values = [Decimal(str(value)) for value in frame[metric['column']].dropna()]
        if not values or any(not value.is_finite() or not 0 <= value <= 14 for value in values):
            raise ValueError
    except (InvalidOperation, ValueError):
        raise StoreError('pH 列没有有效数值，或存在超出 0–14 的值。', 422, 'semantic_wine_values') from None
    value = sum(values, Decimal(0)) / len(values)
    if cancel_check():
        raise InterruptedError('Wine metric cancelled')
    analysis = store.save_analysis(AnalysisResult(task_id=task.task_id, session_id=task.session_id,
        input_versions={dataset['file_id']: dataset['hash']}, metrics={metric['id']: str(value)},
        metric_definitions={metric['id']: {**metric, 'operation': 'mean', 'file_semantic_release': bundle['id'],
            'release_sha256': digest(bundle), 'source_file_id': dataset['file_id'], 'source_sha256': dataset['hash']}}))
    answer = f'{label}的平均 pH 值为 {value:.3f}。'
    if store.settings.sse_stream_enabled:
        from src.task_stream import best_effort_publish
        best_effort_publish(store, task.task_id, 'verified_answer_segment', text=answer, verified=True)
    return dict(status='completed', final_response=answer, analysis_ids=[analysis.analysis_id],
                report_ids=[], execution_mode='semantic_file', tool_calls=0)
