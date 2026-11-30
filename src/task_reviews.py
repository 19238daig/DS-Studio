"""Workspace-scoped, per-reviewer acceptance of delivered answers and reports."""
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field
from src.platform_api import task_sources_visible
from src.platform_db import actor_context, workspace_context
from src.schemas import utcnow
from src.storage import StoreError, identifier


class ReviewInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    decision: Literal['accepted','revise']
    reason: str = Field(default='', max_length=400)
    artifact_id: str | None = None
    manual_minutes: float | None = Field(default=None, gt=0, le=10080, allow_inf_nan=False)
    assisted_minutes: float | None = Field(default=None, gt=0, le=10080, allow_inf_nan=False)
    checked: bool = False
    manual_revisions: int | None = Field(default=None, ge=0, le=1000)
    reason_group: Literal['口径','数值','来源','报告表达','其他'] | None = None


def register_reviews(app, store, prefix):
    def path():
        scope = (workspace_context.get() or {}).get('id', 'default')
        return f'state/indexes/task_reviews/{identifier(scope)}.json'

    def actor():
        return (actor_context.get() or {}).get('id', 'local')

    def reviewable(task_id):
        task = store.get_task(task_id)
        store.get_session(task['session_id'])
        if not task_sources_visible(task):
            raise StoreError('来源授权已变化',403,'source_not_granted')
        return task

    @app.get(prefix+'/tasks/{task_id}/review')
    def get_review(task_id: str, artifact_id: str | None = None):
        task = reviewable(task_id)
        key = (task_id, actor(), artifact_id)
        rows = store.read_json(path(), [])
        entry = next((r for r in rows if (r['task_id'],r['actor'],r['artifact_id']) == key),None)
        return dict(available=task['status']=='succeeded',review=entry)

    @app.post(prefix+'/tasks/{task_id}/review')
    def save_review(task_id: str, data: ReviewInput):
        with store.lock:
            task = reviewable(task_id)
            if task['status'] != 'succeeded':
                raise StoreError('请在任务交付后评价',409,'task_unfinished')
            if data.artifact_id and data.artifact_id not in (task.get('result') or {}).get('report_ids',[]):
                raise StoreError('报告与该任务不匹配',422,'wrong_report')
            rows = store.read_json(path(), [])
            entry = next((r for r in rows if (r['task_id'],r['actor'],r['artifact_id']) ==
                          (task_id,actor(),data.artifact_id)), None)
            if entry is None:
                entry = dict(task_id=task_id, session_id=task['session_id'],actor=actor(),
                             initial_decision=data.decision, created_at=utcnow(), revisions=0)
                rows.append(entry)
            elif entry['decision'] != data.decision or entry['reason'] != data.reason.strip():
                entry['revisions'] += 1
            entry.update(**data.model_dump(exclude={'reason'}),reason=data.reason.strip(),updated_at=utcnow())
            store.write_json(path(),rows)
            return dict(available=True,review=entry)

    @app.get(prefix+'/engineering/task-reviews')
    def review_summary():
        tasks = {t['task_id'] for t in store.list_tasks() if task_sources_visible(t)}
        rows = [r for r in store.read_json(path(),[]) if r['task_id'] in tasks]
        # Return aggregate results without disclosing reviewers' free text or account identifiers.
        return dict(reviewed=len(rows), participants=len({r['actor'] for r in rows}),
                    initially_accepted=sum(r['initial_decision']=='accepted' for r in rows),
                    accepted=sum(r['decision']=='accepted' for r in rows),
                    trials=[{k:r.get(k) for k in ('task_id','artifact_id','decision','manual_minutes','assisted_minutes','manual_revisions','checked','reason_group')}
                            for r in rows])
