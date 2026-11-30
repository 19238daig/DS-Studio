"""Versioned business metrics compiled from trusted, parameterized templates."""
from datetime import date
import re
from src.storage import StoreError
from src.semantic_catalog import digest, metric_definitions

def match_metric_question(task, bundle=None, reference_date=None):
    """Recognize only fully consumed, unambiguous catalog scalar questions.

    Unknown filters, comparisons, multiple metrics and revision instructions
    fall through to the agent. This is an execution optimization, not an LLM
    guess about SQL or a broader grant of data access.
    """
    if (task.database_source_ids != ['olist'] or task.file_ids or task.analysis_ids
            or task.expected_outputs or (task.parent_task_id and not task.constraints.get('source_choice'))
            or task.constraints.get('report_revision')):
        return None
    text = re.sub(r'[\s，,。.!！?？:：；;、]', '', task.request).casefold()
    text = re.sub(r'^(?:请问|请|帮我|查询|查看|统计|计算|olist)+', '', text)
    start = end = None
    if reference_date and text.startswith('今年'):
        text = str(reference_date.year) + '年' + text[2:]
    period = re.match(r'^(\d{4})年(?:(\d{1,2})月)?', text)
    if period:
        year, month = int(period[1]), int(period[2] or 1)
        if not 1900 <= year <= 9998 or not 1 <= month <= 12:
            return None
        start = date(year, month, 1).isoformat()
        end = (date(year + (month == 12), month % 12 + 1, 1) if period[2]
               else date(year + 1, 1, 1)).isoformat()
        text = text[period.end():]
    text = re.sub(r'(?:只给|仅给|只需要|仅返回|只返回)(?:出)?(?:最终)?(?:结论|答案|结果)$', '', text)
    unique_annotation = bool(re.search(r'(?:使用|按)customer_unique_id去重$', text))
    text = re.sub(r'(?:使用|按)customer_unique_id去重$', '', text)
    text = re.sub(r'(?:是多少|有多少|为多少|多少|是什么|总计多少|合计多少)$', '', text)
    text = text.removesuffix('吗')
    for metric in catalog(bundle=bundle):
        names = [metric['name'], *metric.get('fast_query_aliases', [])]
        if text not in [re.sub(r'\s', '', name).casefold() for name in names]:
            continue
        if unique_annotation and metric['id'] != 'delivered_customer_count':
            return None
        allowed = task.database_tables.get('olist')
        if allowed is not None and not set(metric['tables']).issubset(allowed):
            return None
        return dict(source_id='olist', metric_id=metric['id'], start_date=start, end_date=end)
    return None


def catalog(query='', bundle=None):
    return metric_definitions(bundle, query)


def compile_metric(metric_id, start_date=None, end_date=None, *, bundle=None):
    from pydantic import ValidationError
    from src.semantic_query import SemanticQuery, compile_query

    metric = next((m for m in catalog(bundle=bundle) if m['id'] == metric_id), None)
    if metric is None:
        raise StoreError('Unknown catalog metric', 404, 'metric_not_found')
    try:
        query = SemanticQuery(metric_ids=[metric_id], start_date=start_date, end_date=end_date)
    except ValidationError:
        raise StoreError('Invalid ISO date or end date must be after start date', 422, 'invalid_metric_date') from None
    compiled = compile_query(query, bundle)
    return {**compiled, 'metric': metric, 'metric_definition_sha256': digest(metric)}


def run_metric_task(task, store, event, cancel_check):
    from src.agent_runtime import TaskRuntime
    from src.semantic_governance import SemanticGovernance
    from src.semantic_query import SemanticQuery
    runtime = TaskRuntime(task, store, event, cancel_check)
    args = task.constraints['business_metric']
    runtime.check()
    store.update_task(task.task_id, stage='analysis', stages=['understanding', 'analysis'])
    event('agent_assigned', '按已确认的指标口径直接查询数据库', role='main', target='analyst')
    runtime.consume('analyst', 'run_business_metric')
    bundle = SemanticGovernance(store).task_bundle(task)
    compiled = compile_metric(args['metric_id'], args.get('start_date'), args.get('end_date'), bundle=bundle)
    try:
        snapshot = runtime.database.query_semantic(task, args['source_id'],
            SemanticQuery.model_validate(compiled['query']), cancel_check)
    except StoreError as exc:
        if exc.code == 'semantic_period_not_covered':
            return dict(status='waiting_user', final_response=str(exc), analysis_ids=[], report_ids=[])
        raise
    runtime.record_sql(snapshot)
    metric = snapshot['semantic_plan']['definitions'][0]
    value = snapshot['scalar_metrics'][metric['id']]
    runtime.check()
    from decimal import Decimal
    if value is None:
        display = '无符合条件的数据'
    else:
        number = Decimal(str(value))
        display = format(number, ',.0f') if metric['unit'] in {'单', '人'} else format(number, ',.2f')
    period = (f'（购买时间 {args["start_date"]} 至 {args["end_date"]}，结束日不含）'
              if args.get('start_date') and args.get('end_date') else '')
    answer = f'{metric["name"]}{period}：{display}' + (f' {metric["unit"]}。' if value is not None else '。')
    if snapshot['semantic_plan'].get('coverage', {}).get('partial'):
        answer += '所选区间仅部分有数据覆盖。'
    if getattr(store.settings, 'sse_stream_enabled', False):
        from src.task_stream import best_effort_publish
        best_effort_publish(store, task.task_id, 'verified_answer_segment', text=answer, verified=True)
    event('workflow_fast_path', '受控指标查询完成，无需模型调用', role='analyst',
          mode='catalog_metric', additional_model_calls=0)
    return dict(status='completed', final_response=answer, analysis_ids=runtime.analyses,
                report_ids=[], tool_calls=runtime.calls, execution_mode='catalog_metric',
                semantic_metric=dict(id=metric['id'], version=metric['version'], value=value,
                    definition=metric['definition'], unit=metric['unit'], source_id=args['source_id'],
                    definition_sha256=compiled['metric_definition_sha256'],
                    release_id=snapshot['semantic_plan']['release_id']))


def run_structured_task(task, store, event, cancel_check):
    from src.agent_runtime import TaskRuntime
    from src.semantic_api import SemanticRunRequest

    request = SemanticRunRequest.model_validate(task.constraints['semantic_request'])
    runtime = TaskRuntime(task, store, event, cancel_check)
    store.update_task(task.task_id, stage='analysis', stages=['understanding', 'analysis'])
    event('agent_assigned', '执行已校验的语义查询', role='main', target='analyst')
    runtime.consume('analyst', 'run_business_query')
    try:
        snapshot = runtime.database.query_semantic(task, 'olist', request.query, cancel_check)
    except StoreError as exc:
        if exc.code == 'semantic_period_not_covered':
            return dict(status='waiting_user', final_response=str(exc), report_ids=[], analysis_ids=[])
        raise
    analysis = runtime.record_sql(snapshot)
    definitions = snapshot['semantic_plan']['definitions']
    report_ids = []
    if not snapshot['row_count']:
        answer = '所选查询范围内没有符合条件的数据。'
    elif request.html_report:
        from src.result_charts import chart_from_result
        from src.reporting import ReportService
        from src.schemas import ReportLayout

        metric = next(m for m in definitions if m['id'] == request.query.order_by)
        title = metric['name'] + f' Top {snapshot["row_count"]}'
        derived = chart_from_result(runtime, analysis['analysis_id'], snapshot['result_artifact_id'],
            request.query.dimensions[0], metric['id'], title, top_n=request.query.limit, value_label=metric['name'])
        runtime.check()
        store.update_task(task.task_id, stage='report', stages=['understanding', 'analysis', 'report'])
        event('agent_assigned', '使用已验证数据生成报告', role='main', target='report_designer')
        report = ReportService(store).generate(task, [analysis['analysis_id'], derived['analysis_id']],
            title=title, formats=task.expected_outputs if task.constraints.get('agentic_report') else ['html'],
            layout=ReportLayout(include_tables=False, include_metrics_summary=False).model_dump())
        if report.status != 'completed' or not report.report_ids:
            raise StoreError('语义报告未通过发布校验。', 422, 'semantic_report_invalid')
        report_ids = report.report_ids
        answer = '已生成排名报告，可在此对话中预览或下载。'
        if plan := task.constraints.get('agentic_report'):
            answer += f' 本次采用项目排名规则第 {plan["rule_revision"]} 版（Top {request.query.limit}）。'
    elif not request.query.dimensions:
        values = snapshot['scalar_metrics']
        answer = '；'.join(f"{m['name']}：{values[m['id']]} {m['unit']}" if values[m['id']] is not None
                           else f"{m['name']}：没有符合条件的数值" for m in definitions) + '。'
    else:
        answer = f'已按所选口径返回 {snapshot["row_count"]} 组结果，可在任务产物中查看结果表。'
    return dict(status='completed', final_response=answer, analysis_ids=runtime.analyses,
                report_ids=report_ids, execution_mode='semantic_query', tool_calls=runtime.calls)
