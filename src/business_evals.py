"""Independent business acceptance scoring; never supplies answers to agents."""
from decimal import Decimal, InvalidOperation
import hashlib
import json
import re
import time
from pathlib import Path

import httpx
from bs4 import BeautifulSoup

TERMINAL={'succeeded','failed','cancelled','interrupted','waiting_user'}


def numbers(text):
    return [Decimal(x.replace(',','')) for x in re.findall(r'(?<![A-Za-z_\d])[-+]?\d[\d,]*(?:\.\d+)?',text)]


def score_scalar(task, expected, *, max_chars=400):
    answer=task.get('final_response') or ''
    failures=[]
    if not expected: failures.append('缺少正向标准答案')
    if task.get('status')!='succeeded': failures.append('任务未成功：'+task.get('status','unknown'))
    if not answer.strip(): failures.append('最终回答为空')
    if len(answer)>max_chars: failures.append('单指标回答包含过多额外内容')
    actual=numbers(answer)
    for value in expected:
        if value is None:
            if not re.search('无符合|没有|暂无|无数据',answer): failures.append('空集未明确说明')
        elif not any(abs(x-Decimal(str(value)))<=Decimal('.005') for x in actual):
            failures.append('回答与独立SQL真值不一致：'+str(value))
    if re.search(r'\|\s*[-:]|pH_(?:count|median|std)|result_rows|source_rows',answer):
        failures.append('结论混入未请求的明细或技术统计')
    return failures


def score_report(raw, expected_ranking, top_n, *, quality_absent=False):
    soup=BeautifulSoup(raw,'html.parser')
    failures=[]
    conclusion=soup.select_one('.report-conclusion')
    if not conclusion or not re.search('最高|领先|居首|第一|排名',conclusion.get_text()):
        failures.append('缺少直接回答排名问题的结论')
    if conclusion and expected_ranking and str(expected_ranking[0][0]) not in conclusion.get_text():
        failures.append('结论领先类别与独立SQL不一致')
    charts=soup.select('figure.chart-card svg')
    marks=charts[0].select('[id*="dsmark_"]') if charts else []
    if len(marks)!=top_n: failures.append(f'真实SVG数据标记数应为{top_n}，实际{len(marks)}')
    labels=[x.get('data-label','') for x in marks]
    for category,value in expected_ranking[:top_n]:
        if not any(str(category) in label and any(abs(n-Decimal(str(value)))<=Decimal('.005') for n in numbers(label)) for label in labels):
            failures.append('图中缺少正确的类别/数值：'+str(category))
    if soup.select('svg image'): failures.append('图中包含位图')
    if not soup.select('[data-zoom-in]') or not soup.select('[data-chart-export]'): failures.append('缺少图表交互入口')
    if soup.select('table'): failures.append('报告包含不需要的明细表')
    if soup.select('[data-section="metrics_summary"]'): failures.append('包含指标汇总模块')
    if '{{metric:' in soup.get_text(): failures.append('存在未解析的指标占位符')
    if quality_absent and any('数据质量与局限' in x.get_text() for x in soup.select('h2')):
        failures.append('指定删除的模块仍然可见')
    return failures


class LiveClient:
    def __init__(self,base,root):
        self.root=Path(root)
        self.client=httpx.Client(base_url=base.rstrip('/')+'/api/v1/',timeout=60,trust_env=False)

    def request(self,path,payload=None):
        response=self.client.get(path) if payload is None else self.client.post(path,json=payload)
        response.raise_for_status()
        return response.json() if response.content else {}

    def login(self):
        import os
        if not self.request('auth/status')['enabled']: return
        user,password=os.getenv('DS_TEST_USERNAME'),os.getenv('DS_TEST_PASSWORD')
        if not(user and password):
            file=self.root/'.runtime/project-upgrade-20261104/local-owner-credentials.txt'
            raw=file.read_text(encoding='utf8') if file.exists() else ''
            match_user=re.search(r'^Username: (.+)$',raw,re.M)
            match_password=re.search(r'^Password: (.+)$',raw,re.M)
            user=user or (match_user[1] if match_user else '')
            password=password or (match_password[1] if match_password else '')
        if not(user and password): raise RuntimeError('请设置DS_TEST_USERNAME/DS_TEST_PASSWORD；凭据不会写入验收记录。')
        self.request('auth/login',{'username':user,'password':password})

    def run(self,sid,payload,timeout=480):
        started=time.perf_counter()
        tid=self.request(f'sessions/{sid}/messages',payload)['task_id']
        deadline=time.monotonic()+timeout
        try:
            while time.monotonic()<deadline:
                task=self.request('tasks/'+tid)
                if task['status'] in TERMINAL: break
                time.sleep(.35)
            else:
                self.request('tasks/'+tid+'/cancel',{})
                raise TimeoutError('验收超时，已请求取消本次验收任务：'+tid)
        except BaseException:
            self.request('tasks/'+tid+'/cancel',{})
            raise
        events=self.request('tasks/'+tid+'/events')['items']
        return task,events,round(time.perf_counter()-started,3)

    def artifacts(self,task):
        return self.request('tasks/'+task['task_id']+'/artifacts')['items']

    def download(self,artifact):
        response=self.client.get('artifacts/'+artifact['artifact_id']+'/download')
        response.raise_for_status()
        if hashlib.sha256(response.content).hexdigest()!=artifact['hash']:
            raise RuntimeError('下载校验和与产物不符')
        return response.content


def publish(store,sid,report):
    """Local operator publishes evidence atomically, not client-submitted scores."""
    from src.schemas import TaskSpec,utcnow
    task=TaskSpec(session_id=sid,request='真实Olist业务验收结果',intent='business_evaluation')
    with store.lock:
        store.get_session(sid)
        store.create_task(task,kind='business_evaluation')
        store.write_json(f'state/evaluations/{task.task_id}.json',report)
        store.update_task(task.task_id,status='succeeded',stage='succeeded',finished_at=utcnow(),
            result={'status':'completed','final_response':f"业务验收 {report['passed']}/{report['total']} 通过"})
    return task.task_id


def business_runs(store):
    runs=[]
    for task in store.list_tasks():
        if task.get('kind')!='business_evaluation' or task.get('status')!='succeeded': continue
        report=store.read_json(f'state/evaluations/{task["task_id"]}.json')
        if report:
            runs.append(dict(task_id=task['task_id'],session_id=task['session_id'],created_at=task['created_at'],report=report))
    return sorted(runs,key=lambda x:x['created_at'],reverse=True)[:20]
