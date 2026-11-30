"""Re-score stored synthetic model deliveries against current oracles without calling a model."""
import argparse
import hashlib
import json
from pathlib import Path
import sys
from uuid import uuid4
from types import SimpleNamespace

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from src.acceptance_suite import business_cases
from src.eval_database import synthetic_postgres
from src.storage import identifier
from scripts.eval_full import score,score_title_revision


class Archive:
    def __init__(self,root):
        self.root=root.resolve()

    def path(self,relative):
        path=(self.root/relative).resolve()
        if not path.is_relative_to(self.root):
            raise ValueError('Invalid archive path')
        return path

    def read(self,path):
        return json.loads(self.path(path).read_text(encoding='utf8'))

    def get_analysis(self,aid,sid):
        item=self.read('state/indexes/analyses.json')[identifier(aid)]
        if item['session_id']!=sid:
            raise ValueError('Foreign session in archive')
        return SimpleNamespace(**self.read(item['path']))

    def resolve_artifact(self,rid):
        record=self.read('state/indexes/artifacts.json')[identifier(rid)]
        path=self.path(record['relative_path'])
        if hashlib.sha256(path.read_bytes()).hexdigest()!=record['hash']:
            raise ValueError('Archived report checksum changed')
        return path


def main():
    import psycopg
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--runs',nargs='+',default=['273d2702c77e4e93bb78c5806a58af25','e69432100a754c92b9794eb08c8c328b','016dda5b6dad4a5589ad4257317e13e3'])
    args=parser.parse_args()
    cases={c['id']:c for c in business_cases()}
    out=ROOT/'.runtime'/('score-replay-'+uuid4().hex)
    out.mkdir()
    checks=[]
    with synthetic_postgres(out/'postgres') as (_,admin), psycopg.connect(**admin) as conn:
        for rid in args.runs:
            run=ROOT/'.runtime/full-evaluations'/identifier(rid)
            for line in (run/'results.jsonl').read_text(encoding='utf8').splitlines():
                row=json.loads(line)
                workspace=Archive(run/f'{row["repetition"]}-{row["case_id"]}-{row["variant"]}')
                c=cases[row['case_id']]
                record=workspace.read('state/tasks/'+identifier(row['task_id'])+'.json')
                result=record.get('result') or dict(status=record['status'])
                expected=conn.execute(c['sql']).fetchone()[0] if c.get('sql') else c.get('metrics')
                failures=score(workspace,SimpleNamespace(session_id=record['session_id']),result,c,expected)
                if c.get('followup') and not failures:
                    others=[json.loads(p.read_text(encoding='utf8')) for p in workspace.path('state/tasks').glob('*.json')
                            if p.stem!=row['task_id']]
                    follow=next((t for t in others if t['spec']['request']==c['followup']),{})
                    reports=(follow.get('result') or {}).get('report_ids') or []
                    if not reports or not score_title_revision(workspace.resolve_artifact(result['report_ids'][0]).read_bytes(),
                            workspace.resolve_artifact(reports[0]).read_bytes(),'修订后的经营分析'):
                        failures.append('存档报告的修订未通过')
                checks.append(dict(batch=rid,case=c['id'],variant=row['variant'],repetition=row['repetition'],
                    previously_passed=row['passed'],passed=not failures,issues=failures))
    path=out/'summary.json'
    path.write_text(json.dumps(dict(scope='rescored_archived_deliveries',new_model_calls=0,rows=checks),
                              indent=2,ensure_ascii=False),encoding='utf8')
    print(f'Historical deliveries passing current checks: {sum(r["passed"] for r in checks)}/{len(checks)}. {path}')


if __name__=='__main__':
    main()
