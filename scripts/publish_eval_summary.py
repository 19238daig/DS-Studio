"""Export aggregate-only synthetic experiment evidence; no secrets/raw prompts."""
import json
from pathlib import Path
import statistics
import sys
import math
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from src.telemetry import summarize_task
from src.config import get_settings


def main():
    settings=get_settings()
    destination=ROOT/'config/benchmarks/results'; destination.mkdir(parents=True,exist_ok=True)
    published=[]
    for path in (ROOT/'.runtime/full-evaluations').glob('*/manifest.json'):
        root=path.parent
        manifest=json.loads(path.read_text(encoding='utf-8'))
        records = root/'results.jsonl'
        rows=[json.loads(line) for line in records.read_text(encoding='utf-8').splitlines() if line.strip()] if records.exists() else []
        summary=json.loads((root/'summary.json').read_text()) if (root/'summary.json').exists() else None
        groups=[]
        def usage(row):
            workspace=root/f'{row["repetition"]}-{row["case_id"]}-{row["variant"]}'
            tokens=calls=missing=0
            cost=0.0
            logs=list(workspace.glob('state/tasks/*.events.jsonl'))
            complete_cost=bool(logs)
            for events in logs:
                task_path=events.with_suffix('').with_suffix('.json')
                task=json.loads(task_path.read_text(encoding='utf8')) if task_path.exists() else {}
                data = summarize_task(task, [json.loads(line) for line in events.read_text(encoding='utf-8').splitlines() if line.strip()],settings=settings)
                tokens += data['total_tokens'] or 0
                calls += data['model_calls']
                missing += data['unreported_calls']
                complete_cost &= data['cost_status'] in ('estimate','no_model_calls')
                cost+=data['cost_usd'] or 0
            return tokens,calls,missing,cost if complete_cost else None,bool(logs)
        for variant in manifest['variants']:
            selected=[r for r in rows if r['variant']==variant]
            durations=sorted(r['latency_seconds'] for r in selected)
            receipts = [usage(r) for r in selected]
            passed=sum(r['passed'] for r in selected)
            economic_cost=(sum(r[3] for r in receipts)/passed
                           if passed and all(r[3] is not None for r in receipts) else None)
            groups.append(dict(variant=variant,samples=len(selected),passed=sum(r['passed'] for r in selected),
                p50_seconds=round(statistics.median(durations),3) if durations else None,
                p95_seconds=durations[max(0,math.ceil(len(durations)*.95)-1)] if durations else None,
                actual_reported_tokens=sum(r[0] for r in receipts),
                model_calls=sum(r[1] for r in receipts), unreported_calls=sum(r[2] for r in receipts),
                missing_archives=sum(not r[4] for r in receipts),
                usd_per_pass=round(economic_cost,6) if economic_cost is not None else None))
        planned=len(manifest['case_ids'])*manifest['repetitions']*len(manifest['variants'])
        document=dict(version='synthetic-live-v1',run_id=root.name,started_at=manifest['started_at'],
            scope='synthetic_cases_only',implementation_fingerprint=manifest['implementation_fingerprint'],
            source_unchanged=(summary or {}).get('source_unchanged'),
            requested_case_ids=manifest['case_ids'],repetitions=manifest['repetitions'],
            planned=planned, executed=len(rows), passed=sum(r['passed'] for r in rows),
            complete=summary is not None and len(rows)==planned, stop_reason=(summary or {}).get('stop_reason'),
            scoring_version=manifest.get('scoring_version','historical'), budget=(summary or {}).get('budget'),groups=groups,
            cases=[{key:row.get(key) for key in ('case_id','variant','repetition','passed','task_id','latency_seconds')} for row in rows],
            note='Small diagnostic sample. Compare only identical case sets, model options and implementation fingerprints. Not 100-case model accuracy.')
        (destination/(root.name+'.json')).write_text(json.dumps(document,indent=2),encoding='utf-8')
        published.append(root.name)
    print('Exported aggregate-only synthetic runs:',len(published))


if __name__=='__main__':main()
