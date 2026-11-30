"""Conservative presentation-edit route reusing the pinned report and its evidence."""
import re

from src.storage import StoreError


def refers_to_latest_report(text):
    return bool(re.search(r'上一份|刚才(?:的)?|上一次(?:的)?|上个|上一个|这份', text)
                and '报告' in text and re.search(r'改|调整|删除|去掉|换|翻译|新增', text))


def try_rank_revision(task, store, event, cancel_check):
    text = re.sub(r'\s+', '', task.request).casefold().rstrip('。！？?!')
    matched = re.fullmatch(
        r'(?:请|帮我)?(?:把|将)?(?:上一份|这份|刚才的)?(?:报告(?:里的|中的|的)?)?'
        r'top(\d{1,2})(?:报告)?(?:改成|改为|调整为|调整成)top(\d{1,2})', text)
    if not matched:
        return None
    old, new = map(int, matched.groups())
    if not 1 <= new <= 50:
        return None
    revision = task.constraints['report_revision']
    from src.reporting import ReportService
    report_service = ReportService(store)
    base = report_service.read_report(task, revision['base_report_id'])
    if base['hash'] != revision['base_report_hash']:
        raise StoreError('报告版本已变化，请重新选择基准。', 409, 'stale_revision_plan')
    charts = [chart for chart in base['charts'] if chart['visible']
              and (chart.get('edit_spec') or {}).get('top_n') == old]
    if len(charts) != 1:
        return None
    if new > old:
        return dict(status='waiting_user', final_response='扩大排名范围可能需要补查，请确认要用原口径重算，或指定更小的排名范围。',
                    analysis_ids=base['analysis_ids'], report_ids=[])
    if cancel_check():
        raise InterruptedError('Report revision cancelled')
    store.update_task(task.task_id, stage='report', stages=['understanding', 'source_selection', 'report'])
    event('agent_assigned', '复用原报告证据，调整排名展示', role='main', target='report_designer')
    result = report_service.generate(task, base['analysis_ids'], base_report_id=base['report_id'],
        formats=task.expected_outputs or base['formats'], chart_changes=[dict(chart_id=charts[0]['chart_id'], top_n=new)])
    if result.status != 'completed' or not result.report_ids:
        return None
    return dict(status='completed', final_response=f'已将报告的排名展示调整为 Top {new}，原报告已保留。',
                analysis_ids=result.analysis_ids, report_ids=result.report_ids, execution_mode='verified_report')
