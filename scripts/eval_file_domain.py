"""Exercise dated SLA selection, answers, clarification and citations on an isolated API."""
import json
import sys
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient
from src.api import create_app
from src.config import Settings
from src.jobs import execute_task


def main():
    root = ROOT / '.runtime' / ('file-domain-eval-' + uuid4().hex)
    app = create_app(Settings(workspace=root, _env_file=None, api_key='', db_enabled=False, platform_enabled=False))
    store = app.state.store
    rows = []
    with TestClient(app) as client:
        def new_session():
            response = client.post('/api/v1/sessions', json={})
            response.raise_for_status()
            return '/api/v1/sessions/' + response.json()['session_id']

        loaded, empty = new_session(), new_session()
        client.post(loaded + '/after-sales-example').raise_for_status()
        cases = [
            ('old', loaded, '2025-03-31', '50.00%', '2025A', '48 小时'),
            ('new', loaded, '2025-08-31', '33.33%', '2025B', '24 小时'),
            ('no date', loaded, '', None, None, None),
            ('expired', loaded, '2027-01-01', None, None, None),
            ('other session', empty, '2025-08-31', None, None, None),
        ]
        for label, session, day, percentage, version, clause in cases:
            question = '按' + day + '生效的售后制度，计算售后工单超时率'
            submitted = client.post(session + '/messages', json=dict(content=question, source_mode='auto'))
            submitted.raise_for_status()
            tid = submitted.json()['task_id']
            store.update_task(tid, status='running')
            execute_task(tid, store.settings)
            path = '/api/v1/tasks/' + tid
            task = client.get(path).json()
            citation = client.get(path + '/policy-clause')
            sources = {item['name'] for item in task['source_resolution']['sources']}
            if percentage:
                source_ok = sources == {'售后工单示例.csv', f'售后处理制度-{version}.md'}
                answer_ok = task['status'] == 'succeeded' and percentage in task['final_response']
                evidence_ok = citation.is_success and clause in citation.text and version in citation.text
            else:
                source_ok = not sources
                answer_ok = task['status'] == 'waiting_user'
                evidence_ok = citation.status_code == 404 and '/policy-clause' not in task['final_response']
            rows.append(dict(case=label, expected_clarification=percentage is None,
                             source_correct=source_ok, answer_correct=answer_ok, citation_correct=evidence_ok))
    summary = dict(scope='isolated synthetic SLA trial', cases=rows, total=len(rows),
                   answerable=sum(not r['expected_clarification'] for r in rows),
                   necessary_clarifications=sum(r['answer_correct'] and r['expected_clarification'] for r in rows),
                   correct_selections=sum(r['source_correct'] for r in rows),
                   correct_answers=sum(r['answer_correct'] for r in rows if not r['expected_clarification']),
                   wrong_citations=sum(not r['citation_correct'] for r in rows))
    path = root/'summary.json'
    path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf8')
    print(path)
    if not all(r['source_correct'] and r['answer_correct'] and r['citation_correct'] for r in rows):
        raise SystemExit(1)


if __name__ == '__main__':
    main()
