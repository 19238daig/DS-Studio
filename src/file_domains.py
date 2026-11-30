"""Approved, dated SLA contracts for file-backed domains."""
import json
import re
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from src.schemas import AnalysisResult
from src.semantic_catalog import digest
from src.storage import StoreError


def packaged_contracts():
    directory = Path(__file__).resolve().parents[1] / 'config/file-domains'
    return [json.loads(p.read_text(encoding='utf8')) for p in sorted(directory.glob('*.json'))]


def contracts(store):
    from src.semantic_governance import SemanticGovernance
    governance = SemanticGovernance(store)
    state = governance.state()
    if state.get('file_domains_enforced'):
        return governance.active().get('file_domains', []) if state.get('active') else []
    # Earlier releases govern Olist SQL only. The trusted file-domain pilot
    # has the same initial lifecycle as the shipped SQL catalog.
    return packaged_contracts()


def load_trial_files(store, session_id):
    from hashlib import sha256
    from src.schemas import new_id
    fixture=Path(__file__).resolve().parents[1]/'config/benchmarks/after-sales-trial.json'
    sources=json.loads(fixture.read_text(encoding='utf8'))['files']
    with store.lock:
        known=store.list_files(session_id)
        result=[]
        for name,content in sources.items():
            matches=[f for f in known if f['name']==name]
            if matches and (len(matches)!=1 or matches[0]['hash']!=sha256(content.encode('utf8')).hexdigest()):
                raise StoreError('已有同名的不同文件，请在独立会话中载入示例。',409,'trial_name_conflict')
        for name,content in sources.items():
            existing=next((f for f in known if f['name']==name),None)
            if existing:
                store.resolve_file(existing['file_id'],session_id)
                result.append(existing['file_id'])
                continue
            fid=new_id()
            target=store.safe_path(Path('input')/session_id/fid/name,'input')
            target.parent.mkdir(parents=True)
            target.write_bytes(content.encode('utf8'))
            record=store.register_file(target,name,session_id,file_id=fid)
            result.append(record['file_id'])
        return {'file_ids':result}


def resolve_contract(store, question, files):
    """Only fully matched questions enter the fixed calculation; other requests retain their scopes."""
    text = re.sub(r'\s+', '', question).strip('。？?')
    for spec in packaged_contracts():
        aliases = '|'.join(re.escape(s) for s in spec['aliases'])
        names = '|'.join(re.escape(s) for s in spec['policy_aliases'])
        matched = re.fullmatch(r'(?:请|请问)?(?:按|根据|依据)?(\d{4}-\d{2}-\d{2})?(?:生效的)?(?:'+names+r')[，,]?(?:计算|查询)?('+aliases+r')(?:是多少|多少)?',text)
        if not matched:
            continue
        active = next((entry for entry in contracts(store) if entry['id']==spec['id']),None)
        if not active:
            return [],None,'此工作空间尚未发布该文件指标，请发布包含该指标的口径版本。'
        try:
            day=date.fromisoformat(matched[1] or '')
        except ValueError:
            return [],None,'请提供核对制度的有效日期，例如 2025-08-31。'
        rules=[p for p in active['policies'] if date.fromisoformat(p['start'])<=day<date.fromisoformat(p['end'])]
        if len(rules)!=1:
            return [],None,'该日期没有唯一的有效制度，请确认日期或发布适用版本。'
        policy=rules[0]
        selected=[]
        for name in (active['dataset'],policy['filename']):
            candidates=[f for f in files if f['name']==name]
            if len(candidates)!=1:
                return [],None,'当前授权范围内缺少唯一的 '+name+'，请确认所用版本。'
            selected.append(candidates[0]['file_id'])
        binding=dict(metric_id=active['id'],contract_hash=digest(active),as_of=day.isoformat(),
                     policy_version=policy['version'],data_id=selected[0],policy_id=selected[1])
        return selected,binding,None
    return None


def clause_for_task(store, task, binding):
    spec=next((s for s in contracts(store) if s['id']==binding['metric_id']),None)
    if not spec or digest(spec)!=binding['contract_hash']:
        raise StoreError('文件指标口径已变化，请重新选源。',409,'domain_contract_changed')
    policy=next(p for p in spec['policies'] if p['version']==binding['policy_version'])
    fid=binding['policy_id']
    frozen=task.constraints['bound_sources']['files']
    if fid not in task.file_ids or store.get_file(fid,task.session_id)['hash']!=frozen.get(fid):
        raise StoreError('制度来源版本已变化。',409,'policy_source_changed')
    path=store.resolve_file(fid,task.session_id)
    if path.stat().st_size>1024*1024:
        raise StoreError('制度文件超过试点校验范围。',422,'invalid_policy_document')
    paragraphs=[p.strip() for p in path.read_text(encoding='utf-8-sig').splitlines() if p.strip()]
    article=re.match(r'^第\s*(\d+)\s*条',policy['clause'])
    if not article:
        raise StoreError('已审核的制度条款缺少条号。',422,'invalid_policy_document')
    matching=[p for p in paragraphs if re.match(r'^第\s*'+article[1]+r'\s*条',p)]
    if matching != [policy['clause']]:
        raise StoreError('制度条款与已审核版本不一致。',409,'policy_clause_changed')
    return spec,policy


def run_contract(task,store,event,cancel_check):
    from src.data import DataService
    from src.source_selection import verify_bound
    binding=task.constraints['file_domain']
    verify_bound(store,task,files=True)
    spec,policy=clause_for_task(store,task,binding)
    frame=DataService(store).read_table(binding['data_id'],task.session_id)
    fields=spec['fields']
    if not set(fields.values())<=set(frame.columns):
        raise StoreError('工单缺少口径定义要求的字段。',422,'invalid_domain_columns')
    seen=set()
    late=total=0
    for index,(key,closed,value) in enumerate(frame[[fields['id'],fields['date'],fields['value']]].itertuples(index=False,name=None)):
        if index % 1024 == 0 and cancel_check():
            raise InterruptedError('File analysis cancelled')
        try:
            day=date.fromisoformat(str(closed)).isoformat()
            hours=Decimal(str(value))
            if not hours.is_finite() or hours<0 or str(key).strip().lower() in {'','nan','none'} or key in seen:
                raise ValueError
        except (InvalidOperation,ValueError):
            raise StoreError('无法核对工单粒度、日期或处理时长。',422,'invalid_domain_values') from None
        seen.add(key)
        if policy['start'] <= day <= binding['as_of']:
            total+=1
            late+=hours>policy['threshold']
    percent=Decimal(late)*100/total if total else None
    ref=f'/api/v1/tasks/{task.task_id}/policy-clause'
    article=re.match(r'^第\s*\d+\s*条',policy['clause'])[0]
    answer=(f'{spec["aliases"][0]}为 {percent:.2f}%（{late}/{total}）。' if total else '该时段没有符合口径的记录。')
    answer+=f'按 {policy["start"]} 至 {binding["as_of"]} 的{spec["grain"]}计算。[制度 {policy["version"]} {article}]({ref})'
    verify_bound(store,task,files=True)
    clause_for_task(store,task,binding)
    if cancel_check():
        raise InterruptedError('File analysis cancelled')
    evidence=store.save_analysis(AnalysisResult(task_id=task.task_id,session_id=task.session_id,
        input_versions=task.constraints['bound_sources']['files'],metrics={spec['id']:str(percent) if total else None},
        metric_definitions={spec['id']:{**binding,'grain':spec['grain'],'unit':'%','numerator':late,'denominator':total}}))
    event('agent_assigned','按已审核的工单口径计算',role='main',target='analyst')
    return dict(status='completed',final_response=answer,analysis_ids=[evidence.analysis_id],report_ids=[],
                execution_mode='semantic_file',tool_calls=0)
