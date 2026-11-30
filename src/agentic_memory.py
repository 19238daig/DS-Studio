"""Scoped event ledger, four-layer context assembly and bounded memory recall."""
from __future__ import annotations

from datetime import date, datetime, timezone
import hashlib
import re
from time import monotonic
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field

from src.memory import safe_content
from src.platform_api import task_sources_visible
from src.platform_db import actor_context, workspace_context
from src.schemas import new_id, utcnow
from src.storage import StoreError, identifier

POLICY = 'memory-v2.1'
ZONE = 'America/Sao_Paulo'
ROOT = 'state/indexes/agentic-memory'
FACTS = {'profile': ('report_format', 'answer_style'), 'project': ('report_top_n',)}
FORMATS = {'html': ['html'], 'xlsx': ['xlsx'], 'both': ['html', 'xlsx']}
LABELS = {'report_format': '报告格式', 'answer_style': '回答详略', 'report_top_n': '项目报告排名'}
SKILL = 'olist-regional-ranking'
REPORT = re.compile(r'(?:按项目规则|用已验证流程)生成(19\d{2}|20\d{2})年(1[0-2]|[1-9])月olist州销售排名报告', re.I)
SET_PROFILE = re.compile(r'(?:请)?(?:(?:记住)[，,:：\s]*(?:以后)?|以后)[，,:：\s]*报告(?:默认)?(?:格式)?(?:用|为|是)(html|xlsx|excel|html和excel|html和xlsx)', re.I)
READ_FACT = re.compile(r'(?:查一下|查询)?(报告格式|回答详略|项目报告排名)(?:是什么|是多少|规则)?(?:[，, ]*(\d{4}-\d{2}-\d{2})(?:生效时|时)?)?', re.I)
READ_HISTORY = re.compile(r'(?:回顾|回忆|查找)历史(?:对话)?[：:]?\s*(.{0,60})', re.I)


class FactChange(BaseModel):
    model_config = ConfigDict(extra='forbid')
    scope: Literal['profile', 'project']
    key: str = Field(max_length=40)
    value: str | int | None
    effective_from: date
    expected_revision: int = Field(ge=0)
    request_id: str = Field(pattern=r'^[a-zA-Z0-9_-]{1,80}$')
    reason: str = Field(min_length=1, max_length=200)
    corrects: str | None = Field(default=None, pattern=r'^[0-9a-f]{32}$')


def as_of_day() -> date:
    return datetime.now(ZoneInfo(ZONE)).date()


def timestamp(value: datetime | None) -> str:
    if value is None:
        return utcnow()
    if value.tzinfo is None:
        raise StoreError('记录时间需包含时区。', 422, 'memory_time')
    return value.astimezone(timezone.utc).isoformat()


def fact_at(events, key, day, known_at):
    """Corrections replace their target only after the correction is known."""
    known = [e for e in events if e['key'] == key and e['recorded_at'] <= known_at]
    replaced = {e['corrects'] for e in known if e['corrects']}
    live = [e for e in known if e['event_id'] not in replaced and e['effective_from'] <= day]
    if not live:
        return None
    item = max(live, key=lambda e: (e['effective_from'], e['revision']))
    return item if item['value'] is not None else None


def topic_for(task, record):
    if (record.get('result') or {}).get('report_ids') or '报告' in task.request:
        return '报告'
    if 'olist' in task.database_source_ids:
        return 'Olist'
    if '葡萄酒' in task.request:
        return '葡萄酒'
    if record['status'] == 'waiting_user':
        return '待确认'
    return '数据分析'


def outcome_event(task, record):
    result = record.get('result') or {}
    plan = task.constraints.get('agentic_report')
    learned = (record['status'] == 'succeeded' and plan and result.get('report_ids')
               and result.get('analysis_ids') and result.get('execution_mode') == 'semantic_query')
    return dict(
        event_id=hashlib.sha256(f'memory-outcome:{task.task_id}'.encode()).hexdigest()[:32],
        task_id=task.task_id, session_id=task.session_id, message_id=record.get('message_id'),
        recorded_at=record.get('finished_at') or record['updated_at'],
        category=topic_for(task, record), status=record['status'],
        topics=['Olist', '销售额'] if 'olist' in task.database_source_ids else [],
        skill={k: plan[k] for k in ('period', 'fingerprint')} if learned else None,
        analysis_ids=result.get('analysis_ids', []), report_ids=result.get('report_ids', []),
    )


class MemoryPolicy:
    def __init__(self, store, task=None):
        self.store, self.task = store, task
        scope = workspace_context.get()
        actor = actor_context.get() or {}
        self.workspace = identifier(scope['id']) if scope else 'default'
        self.actor = actor.get('id') if store.platform else 'local'
        self.role = scope.get('role') if scope else 'owner'
        self.scope = scope
        if task and store.platform:
            self.actor = store.get_task(task.task_id).get('submitted_by')
            membership = next((w for w in store.platform.workspaces(self.actor)
                               if w['id'] == self.workspace), None) if self.actor else None
            self.actor = self.actor if membership else None
            self.scope = membership
            self.role = membership['role'] if membership else None

    def path(self, scope):
        if not self.actor:
            raise StoreError('记忆需要当前工作空间的登录身份。', 403, 'memory_identity_required')
        owner = 'project' if scope == 'project' else 'user-' + identifier(self.actor)
        return f'{ROOT}/{self.workspace}/{owner}/{scope}.json'

    def facts(self, scope):
        return self.store.read_json(self.path(scope), [])

    def overview(self, valid_on=None, known_at=None):
        day = (valid_on or as_of_day()).isoformat()
        known = timestamp(known_at)
        output = {}
        for scope, fields in FACTS.items():
            events = self.facts(scope)
            output[scope] = {key: {'current': fact_at(events, key, day, known),
                                   'revision': max((e['revision'] for e in events if e['key'] == key), default=0),
                                   'history': [e for e in events if e['key'] == key and e['recorded_at'] <= known][-30:]}
                             for key in fields}
        return {'layers': output, 'valid_on': day, 'known_at': known,
                'can_edit_profile': self.role in {'owner', 'analyst'},
                'can_edit_project': self.role == 'owner', 'policy': POLICY}

    def remember(self, change, source):
        if self.role == 'viewer' or (change.scope == 'project' and self.role != 'owner'):
            raise StoreError('当前角色不能修改这项记忆。', 403, 'memory_write_denied')
        value = change.value
        if change.key not in FACTS[change.scope]:
            raise StoreError('不支持此档案字段。', 422, 'memory_fact_key')
        if value is not None and not (
            (change.key == 'report_format' and isinstance(value, str) and value in FORMATS)
            or (change.key == 'answer_style' and value in ('concise', 'detailed'))
            or (change.key == 'report_top_n' and type(value) is int and 1 <= value <= 27)
        ):
            raise StoreError('记忆值不符合字段约束。', 422, 'memory_fact_value')
        reason = safe_content(change.reason, self.store.settings.api_key.get_secret_value())
        with self.store.lock:
            events = self.facts(change.scope)
            body = change.model_dump(mode='json')
            existing = next((item for item in events if item['request_id'] == change.request_id
                             and item['actor_id'] == self.actor), None)
            if existing:
                # Retry tokens are bound to the original intention and version.
                if existing['change'] != body:
                    raise StoreError('记忆请求已用于另一项更改。', 409, 'memory_idempotency')
                return existing
            versions = [item for item in events if item['key'] == change.key]
            revision = versions[-1]['revision'] if versions else 0
            if change.expected_revision != revision:
                raise StoreError('这项记忆已经更新，读取新版本后再修改。', 409, 'memory_version_conflict')
            if change.corrects:
                historical = {e['event_id'] for e in versions} - {e['corrects'] for e in versions}
                if change.corrects not in historical:
                    raise StoreError('指定的更正目标已变化。', 409, 'memory_version_conflict')
            entry = dict(body, event_id=new_id(), actor_id=self.actor, revision=revision + 1,
                         recorded_at=utcnow(), source=source, reason=reason, change=body)
            self.store.write_json(self.path(change.scope), [*events, entry])
            return entry

    def read_fact(self, key, day=None, known_at=None):
        scope = next((s for s, fields in FACTS.items() if key in fields), None)
        if not scope or not self.actor:
            return None
        return fact_at(self.facts(scope), key, (day or as_of_day()).isoformat(), timestamp(known_at))

    def observe(self, task, record):
        """Project verified task outcomes without copying prompts or answer text."""
        if not self.actor or record['status'] not in {'succeeded', 'waiting_user'}:
            return
        with self.store.lock:
            rows = self.store.read_json(self.path('history'), [])
            if any(row['task_id'] == task.task_id for row in rows):
                return
            self.store.write_json(self.path('history'), [*rows, outcome_event(task, record)])

    def rebuild_history(self):
        """Replay this user's surviving, authorized task ledger into the topic view."""
        from src.schemas import TaskSpec
        path = self.path('history')
        with self.store.lock:
            if self.store.platform:
                with self.store.platform.connection() as conn:
                    records = [row[0] for row in conn.execute(
                        """SELECT body FROM ds_platform.records WHERE path LIKE 'state/tasks/%%'
                         AND body->>'workspace_id'=%s AND body->>'submitted_by'=%s
                         AND body->>'kind'='message' AND body->>'status' IN ('succeeded','waiting_user')""",
                        (self.workspace, self.actor))]
            else:
                records = self.store.list_tasks()
            rebuilt = []
            for record in records:
                if (record.get('kind') != 'message' or record['status'] not in {'succeeded', 'waiting_user'}
                        or (record.get('result') or {}).get('execution_mode') == 'agentic_memory'
                        or not task_sources_visible(record, self.scope)):
                    continue
                try:
                    self.store.get_session(record['session_id'])
                except StoreError:
                    continue
                rebuilt.append(outcome_event(TaskSpec.model_validate(record['spec']), record))
            rebuilt.sort(key=lambda row: (row['recorded_at'], row['task_id']))
            self.store.write_json(path, rebuilt)
        return {'replayed': len(rebuilt)}

    def history(self, query='', *, current_only=False, limit=5):
        if not self.actor:
            return []
        rows = self.store.read_json(self.path('history'), [])
        output = []
        deadline = monotonic() + 0.5
        for row in reversed(rows[-250:]):
            if monotonic() > deadline:
                break
            if current_only and (not self.task or row['session_id'] != self.task.session_id):
                continue
            if query and query.casefold() not in ' '.join([row['category'], *row.get('topics', [])]).casefold():
                continue
            try:
                task = self.store.get_task(row['task_id'])
                if task.get('submitted_by', 'local' if not self.store.platform else None) != self.actor:
                    continue
                if task['session_id'] != row['session_id'] or task['status'] != row['status']:
                    continue
                if not task_sources_visible(task, self.scope):
                    continue
                self.store.get_session(row['session_id'])
            except StoreError:
                continue
            output.append(row)
            if len(output) >= limit:
                break
        return output

    def metadata(self):
        session = self.store.get_session(self.task.session_id)
        return {'task_id': self.task.task_id, 'session_id': self.task.session_id,
                'timezone': ZONE, 'local_date': as_of_day().isoformat(),
                'language': 'zh-CN' if re.search(r'[\u4e00-\u9fff]', self.task.request) else 'und',
                'channel': session.get('channel', 'workbench')}

    def window(self):
        """Use a conservative UTF-8 byte budget, leaving the active request intact."""
        session = self.store.get_session(self.task.session_id)
        remaining = 12000
        result = []
        for message in reversed(session.get('messages', [])[-24:]):
            if message.get('task_id') == self.task.task_id:
                continue
            if message.get('task_id'):
                try:
                    if not task_sources_visible(self.store.get_task(message['task_id']), self.scope):
                        continue
                except StoreError:
                    continue
            text = message['content'].encode('utf-8')
            if len(text) > remaining:
                if result:
                    break
                text = text[:remaining]
            result.append({'role': message['role'], 'content': text.decode('utf-8', errors='ignore')})
            remaining -= len(text)
            if remaining <= 0 or len(result) >= 12:
                break
        return list(reversed(result))

    def profile(self):
        """Project only current preference values, with provenance for recall."""
        if not self.actor:
            return {}
        events = self.facts('profile')
        now = utcnow()
        return {key: item['value'] for key in FACTS['profile']
                if (item := fact_at(events, key, as_of_day().isoformat(), now))}



def remember_format(policy, value, message_id):
    with policy.store.lock:
        versions = [e for e in policy.facts('profile') if e['key'] == 'report_format']
        existing = next((e for e in versions if e['request_id'] == policy.task.task_id), None)
        if existing:
            return existing
        return policy.remember(FactChange(scope='profile', key='report_format', value=value,
            expected_revision=versions[-1]['revision'] if versions else 0, request_id=policy.task.task_id,
            effective_from=as_of_day(), reason='用户明确要求保存默认报告格式'),
            {'session_id': policy.task.session_id, 'task_id': policy.task.task_id, 'message_id': message_id})


def consult(policy, event, *, key=None, query='', day=None, known_at=None):
    """Select one view, verify its source, and return bounded evidence."""
    if key:
        item = policy.read_fact(key, day, known_at)
        items = [{k: item[k] for k in ('event_id', 'key', 'value', 'effective_from', 'recorded_at',
                                      'reason', 'revision', 'source')}] if item else []
    else:
        items = [{k: row[k] for k in ('event_id', 'task_id', 'session_id', 'category', 'recorded_at', 'status')}
                 for row in policy.history(query[:60], limit=4)]
    stop = 'evidence_found' if items else 'insufficient_evidence'
    event('memory_consulted', '已查证可用记忆' if items else '没有找到可用的历史证据',
          policy=POLICY, view='facts' if key else 'summary', evidence_ids=[item['event_id'] for item in items],
          stop_reason=stop)
    return {'items': items, 'stop_reason': stop}


def plan_message(task, store, event):
    """Recognize explicit memory requests before database selection or model calls."""
    text = task.request.strip().rstrip('。？?!！')
    match = SET_PROFILE.fullmatch(text) or READ_FACT.fullmatch(text) or READ_HISTORY.fullmatch(text)
    report = REPORT.fullmatch(re.sub(r'\s+', '', text))
    if not match and not report:
        return task, None
    policy = MemoryPolicy(store, task)
    def reply(answer, **extra):
        return task, dict(status='completed', final_response=answer, report_ids=[], analysis_ids=[],
                          execution_mode='agentic_memory', **extra)
    if not policy.actor:
        return reply('登录当前工作空间后即可使用这项记忆。')
    if found := SET_PROFILE.fullmatch(text):
        value = found[1].lower()
        value = 'both' if '和' in value else 'xlsx' if value == 'excel' else value
        return reply('已更新你的默认报告格式。', _memory_format=value)
    if found := READ_FACT.fullmatch(text):
        key = next(k for k, label in LABELS.items() if label == found[1])
        try:
            day = date.fromisoformat(found[2]) if found[2] else as_of_day()
        except ValueError:
            return reply('请提供有效日期，格式为 YYYY-MM-DD。')
        evidence = consult(policy, event, key=key, day=day)['items']
        if not evidence:
            return reply(f'{day} 没有已生效的{found[1]}记录。')
        item = evidence[0]
        value = {'html': 'HTML', 'xlsx': 'Excel', 'both': 'HTML 和 Excel',
                 'concise': '简洁', 'detailed': '详细'}.get(item['value'], item['value'])
        return reply(f'{day} 的{found[1]}为 **{value}**（版本 {item["revision"]}，'
                     f'自 {item["effective_from"]} 生效）。来源：{item["reason"]}。', memory_evidence=evidence)
    if found := READ_HISTORY.fullmatch(text):
        result = consult(policy, event, query=found[1].strip())
        if not result['items']:
            return reply('没有找到授权范围内的相关历史摘要。可尝试“回顾历史：报告”或“回顾历史：葡萄酒”。')
        titles = [f'- {i["recorded_at"][:10]} · {i["category"]} · [查看会话](/sessions/{i["session_id"]}/chat)'
                  for i in result['items']]
        return reply('找到以下历史记录：\n' + '\n'.join(titles), memory_evidence=result['items'])
    if (task.constraints.get('source_mode') != 'auto' or task.file_ids or task.database_source_ids
            or task.analysis_ids or task.constraints.get('report_revision')
            or task.constraints.get('source_files_explicit') or task.constraints.get('database_sources_explicit')
            or task.constraints.get('database_tables_explicit')):
        return reply('该排名报告使用工作空间授权的 Olist 数据。请选择自动选源并清除本轮手动限定。')
    evidence = consult(policy, event, key='report_top_n')['items']
    if not evidence:
        return reply('当前没有生效的项目报告排名规则。请由空间所有者在 Agent 记忆中登记排名范围。')
    from src.semantic_catalog import digest
    from src.semantic_governance import SemanticGovernance
    from src.source_selection import enabled
    if not enabled(store.settings, policy.scope) or (policy.scope and 'olist' not in policy.scope['sources']):
        return reply('当前空间未授权自动使用 Olist 数据。')
    bundle = SemanticGovernance(store).active()
    if not bundle:
        return reply('当前工作空间未提供有效的 Olist 指标口径。')
    from src.build_info import source_fingerprint
    from src.semantic_query import SemanticQuery
    year, month = map(int, report.groups())
    start = date(year, month, 1)
    end = date(year + (month == 12), month % 12 + 1, 1)
    version = digest({'skill': SKILL, 'policy': POLICY, 'implementation': source_fingerprint(), 'bundle': bundle})
    candidates = skill_evidence(policy, version)
    if text.startswith('用已验证流程') and len(candidates) < 2:
        event('memory_skill', '流程尚未在两个不同月份验证', policy=POLICY, stop_reason='not_validated')
        return reply('该流程尚未通过两个不同月份的交付验证。可先按项目规则生成两份不同月份的报告。')
    if len(candidates) >= 2:
        event('memory_skill', '复用已验证的排名报告流程，重新查询本次月份数据',
              policy=POLICY, skill=SKILL, version=version, evidence_ids=[r['event_id'] for r in candidates])
    query = SemanticQuery(metric_ids=['delivered_item_gmv'], dimensions=['customer_state'],
                          start_date=start, end_date=end, order_by='delivered_item_gmv',
                          limit=evidence[0]['value'])
    previous = task.constraints.get('source_retry_selection', {}).get('semantic_request')
    if previous and previous.get('query') != query.model_dump(mode='json'):
        return reply('项目规则已变化，请重新提交报告问题以采用当前规则。')
    formats = task.expected_outputs or FORMATS[policy.profile().get('report_format', 'html')]
    plan = {'period': start.isoformat(), 'fingerprint': version, 'query': query.model_dump(mode='json'),
            'rule_event_id': evidence[0]['event_id'], 'rule_revision': evidence[0]['revision'],
            'bundle_sha256': digest(bundle), 'skill_id': SKILL if len(candidates) >= 2 else None}
    task = task.model_copy(update={'expected_outputs': formats, 'constraints': {
        **task.constraints, 'agentic_report': plan}})
    store.update_task(task.task_id, spec=task.model_dump())
    return task, None


def skill_evidence(policy, version):
    """Two distinct successful periods and still-present report artifacts."""
    selected = {}
    for row in policy.history(limit=30):
        skill = row['skill']
        if not skill or skill['fingerprint'] != version or skill['period'] in selected:
            continue
        try:
            if not row['report_ids'] or not row['analysis_ids']:
                continue
            for aid in row['analysis_ids']:
                policy.store.get_analysis(aid, row['session_id'])
            for artifact in row['report_ids']:
                policy.store.resolve_artifact(artifact)
        except (StoreError, OSError):
            continue
        selected[skill['period']] = row
        if len(selected) == 2:
            break
    return list(selected.values())

