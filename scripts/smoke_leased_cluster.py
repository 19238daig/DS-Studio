"""Zero-model dual-container failover rehearsal in an isolated synthetic demo.

Host: python scripts/smoke_leased_cluster.py run
The worker/probe commands are restricted to the harness's private demo database.
"""
import argparse
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def checked_store():
    from src.storage import Store
    store = Store()
    s = store.settings
    if (s.platform_db_host != 'database' or s.platform_db_name != 'studio' or
            s.worker_mode != 'leased' or not s.cluster_storage_id.startswith('ds-cluster-') or
            s.api_key.get_secret_value()):
        raise SystemExit('Probe execution requires the isolated keyless ds-cluster-* demo')
    return store


def probe_runner(task, store, event, cancelled):
    from src.jobs import dispatch_task
    from src.leases import LeaseLost
    if task.intent != 'lease_probe':
        return dispatch_task(task, store, event, cancelled)
    from src.storage import identifier
    run_id = identifier(task.constraints['probe_run'])
    directory = store.safe_path('state/cluster-probes/' + run_id)
    directory.mkdir(parents=True, exist_ok=True)
    if task.request == 'gate' and store.lease.token == 1:
        marker = dict(host=socket.gethostname(), parent_pid=os.getppid(), owner=store.lease.owner)
        (directory / 'old-child.json').write_text(json.dumps(marker))
        deadline = time.monotonic() + 120
        while not (directory / 'release').exists():
            if time.monotonic() > deadline:
                raise TimeoutError('Probe gate timed out')
            time.sleep(.1)
        try:
            event('late_forbidden', 'Late old execution must be fenced')
        except LeaseLost:
            (directory / 'late-rejected').write_text('fenced')
            raise
    if task.request == 'sandbox':
        from src.execution import DockerExecutor
        code = """import json, pathlib, os
import pandas as pd
assert os.environ.get('API_KEY') is None
manifest=json.loads(pathlib.Path('/script/input_manifest.json').read_text())
values=pd.read_csv(manifest[0]['path'])['amount']
pathlib.Path('/output/result.json').write_text(json.dumps({
 'metrics': {'mean':float(values.mean())}, 'metric_definitions':{'mean':'Mean of synthetic amounts'},
 'tables': [], 'charts': [], 'findings': [], 'limitations': []},allow_nan=False))
"""
        result = DockerExecutor(store).run_python(task, code)
        assert result.metrics['mean'] == 150
        return dict(final_response='Synthetic sandbox mean: 150', analysis_ids=[result.analysis_id])
    event('synthetic_done', 'Deterministic failover probe')
    return dict(final_response=f'accepted:{task.request}:token:{store.lease.token}')


def container_action(action, run_id=None):
    store = checked_store()
    if action == 'worker':
        from src.leased_worker import LeasedWorker
        LeasedWorker(store).run_forever(probe_runner)
        return
    if action == 'enqueue':
        from src.schemas import TaskSpec, new_id
        run_id = new_id()
        first = store.new_session('Synthetic lease failover')['session_id']
        second = store.new_session('Independent synthetic queue')['session_id']
        files = [f['file_id'] for f in store.list_files(first) if f['name'] == 'synthetic_sales.csv']
        tasks = {}
        for name, sid in [('gate', first), ('successor', first), ('independent', second), ('sandbox', second)]:
            spec = TaskSpec(session_id=sid, request=name, intent='lease_probe',
                            constraints={'probe_run': run_id}, file_ids=files if name=='sandbox' else [])
            tasks[name] = store.create_task(spec, kind='message')['task_id']
        directory = store.safe_path('state/cluster-probes/' + run_id)
        directory.mkdir(parents=True)
        (directory / 'tasks.json').write_text(json.dumps(tasks))
        print(json.dumps(dict(run_id=run_id, tasks=tasks)))
        return
    from src.storage import identifier
    run_id = identifier(run_id)
    directory = store.safe_path('state/cluster-probes/' + run_id)
    tasks = json.loads((directory / 'tasks.json').read_text())
    if action == 'release':
        (directory / 'release').touch()
        print('{}')
        return
    records = {key: store.get_task(tid) for key, tid in tasks.items()}
    marker = directory / 'old-child.json'
    state = dict(tasks={key:dict(status=r['status'], token=r.get('fencing_token'), error=r.get('error')) for key,r in records.items()},
                 marker=json.loads(marker.read_text()) if marker.exists() else None,
                 old_rejected=(directory / 'late-rejected').exists())
    if action == 'verify':
        assert all(r['status']=='succeeded' for r in records.values())
        assert records['gate']['fencing_token'] == 2
        assert state['old_rejected']
        messages = store.get_session(records['gate']['session_id'])['messages']
        assert len(messages)==2 and messages[0]['content']=='accepted:gate:token:2'
        assert not any(e['type']=='late_forbidden' for e in store.list_events(tasks['gate']))
        analysis = store.get_analysis(records['sandbox']['result']['analysis_ids'][0], records['sandbox']['session_id'])
        assert analysis.metrics['mean']==150
        assert all('/attempt_' in a.relative_path for a in store.list_artifacts(tasks['sandbox']))
        from src.leases import worker_status
        state.update(verified=True, external_models_called=False, database_fencing=True,
                     same_session_fifo=True, sandbox_mean=150,
                     worker_instances=len(worker_status(store)['workers']))
    print(json.dumps(state))


def run(folder):
    from scripts.demo_stack import initialize
    folder = folder.resolve()
    if not folder.is_relative_to((ROOT / '.runtime').resolve()):
        raise SystemExit('Probe configuration must stay under workspace .runtime')
    folder.mkdir(parents=True, exist_ok=True)
    env = folder / 'demo.env'
    if not env.exists():
        initialize(folder, 'ds-cluster-demo', 18445)
    values = dict(line.split('=',1) for line in env.read_text().splitlines() if '=' in line)
    if not values['COMPOSE_PROJECT_NAME'].startswith('ds-cluster-'):
        raise SystemExit('Only an isolated ds-cluster-* project can run fault injection')
    values.update(DEMO_WORKER_MODE='leased', DEMO_WORKER_REPLICAS='2', DEMO_LEASE_SECONDS='6')
    env.write_text('\n'.join(k+'='+v for k,v in values.items())+'\n', encoding='utf-8')
    override = folder / 'probe-compose.json'
    override.write_text(json.dumps(dict(services=dict(worker=dict(command=['python','scripts/smoke_leased_cluster.py','worker'])))))
    compose = ['docker','compose','--env-file',str(env),'-f',str(ROOT/'docker-compose.demo.yml'),'-f',str(override)]
    def command(arguments, capture=False):
        result = subprocess.run(arguments, cwd=ROOT, capture_output=True, timeout=240,
                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        with (folder/'probe.log').open('ab') as log:
            log.write(result.stdout); log.write(result.stderr)
        if result.returncode:
            raise RuntimeError('Isolated cluster command failed; inspect private probe.log')
        return result.stdout.decode().strip() if capture else None
    def action(name, run_id=None):
        cmd = compose+['exec','-T','api','python','scripts/smoke_leased_cluster.py',name]
        if run_id: cmd+=['--run-id',run_id]
        return json.loads(command(cmd, True))
    def until(predicate, timeout=90):
        deadline=time.monotonic()+timeout
        while time.monotonic()<deadline:
            result=predicate()
            if result: return result
            time.sleep(.5)
        raise TimeoutError('Cluster probe evidence timed out')
    paused=None
    try:
        command(compose+['up','-d','--scale','worker=1','--wait','--wait-timeout','180'])
        run_id=action('enqueue')['run_id']
        state=until(lambda: (s if (s:=action('state',run_id))['marker'] else None))
        ids=command(compose+['ps','-q','worker'],True).splitlines()
        assert len(ids)==1
        first=ids[0]
        marker=state['marker']
        hostname=command(['docker','exec',first,'hostname'],True)
        assert hostname==marker['host'] and isinstance(marker['parent_pid'],int) and marker['parent_pid']>1
        command(compose+['up','-d','--scale','worker=2','--wait','--wait-timeout','180'])
        until(lambda: action('state',run_id)['tasks']['independent']['status']=='succeeded')
        assert action('state',run_id)['tasks']['successor']['status']=='queued'
        paused=(first,marker['parent_pid'])
        command(['docker','exec',first,'python','-c',f'import os,signal; os.kill({paused[1]},signal.SIGSTOP)'])
        until(lambda: action('state',run_id)['tasks']['gate']['status']=='succeeded')
        action('release',run_id)
        until(lambda: action('state',run_id)['old_rejected'])
        command(['docker','exec',first,'python','-c',f'import os,signal; os.kill({paused[1]},signal.SIGCONT)'])
        paused=None
        until(lambda: all(t['status']=='succeeded' for t in action('state',run_id)['tasks'].values()))
        evidence=action('verify',run_id)
        assert evidence['worker_instances']==2
        (folder/'cluster-acceptance.json').write_text(json.dumps(evidence,indent=2),encoding='utf-8')
        print(json.dumps(evidence,indent=2))
    finally:
        if paused:
            command(['docker','exec',paused[0],'python','-c',f'import os,signal; os.kill({paused[1]},signal.SIGCONT)'])


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=['run','worker','enqueue','state','release','verify'])
    parser.add_argument('--directory',type=Path,default=ROOT/'.runtime/leased-cluster')
    parser.add_argument('--run-id')
    args=parser.parse_args()
    if args.action=='run':run(args.directory)
    else:container_action(args.action,args.run_id)


if __name__=='__main__':
    main()
