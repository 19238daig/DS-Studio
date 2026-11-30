"""Replay zero-model file queries over loopback HTTP against a disposable, single Worker."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import math
import os
from pathlib import Path
import socket
import sys
import threading
import time
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))


def run_group(root, clients, count):
    import httpx
    import uvicorn
    from src.config import Settings
    from src.api import create_app
    from src.jobs import Worker

    workspace=root/f'clients-{clients}'
    settings=Settings(workspace=workspace, api_key='',db_enabled=False,platform_enabled=False,
        auto_source_enabled=True, warm_executor=True, worker_concurrency=1, sse_stream_enabled=True)
    app=create_app(settings)
    (workspace/'KB'/'winequality-white.csv').write_text('pH;quality\n3;6\n4;5\n',encoding='utf8')
    worker=Worker(app.state.store)
    stop=threading.Event()
    def coordinate():
        with worker.lock:
            try:
                worker.recover()
                while not stop.is_set():
                    worker._cycle()
                    stop.wait(.2)
            finally:
                worker._stop_executor()
    coordinator=threading.Thread(target=coordinate)
    sock=socket.socket()
    sock.bind(('127.0.0.1',0))
    url=f'http://127.0.0.1:{sock.getsockname()[1]}/api/v1/'
    server=uvicorn.Server(uvicorn.Config(app, log_level='error',access_log=False))
    api_thread=threading.Thread(target=server.run,kwargs={'sockets':[sock]})
    api_thread.start()
    coordinator.start()
    rows=[]
    try:
        until=time.monotonic()+45
        while not server.started:
            if time.monotonic()>until or not api_thread.is_alive(): raise RuntimeError('API startup failed')
            time.sleep(.05)
        def submit(lane):
            with httpx.Client(base_url=url,trust_env=False,timeout=45) as client:
                sid=client.post('sessions',json={'title':'Latency replay'}).raise_for_status().json()['session_id']
                for n in range(lane,count,clients):
                    begin=time.perf_counter()
                    tid=client.post(f'sessions/{sid}/messages',json={'content':'白葡萄酒的平均pH是多少？',
                        'source_mode':'auto'}).raise_for_status().json()['task_id']
                    limit=time.monotonic()+90
                    while time.monotonic()<limit:
                        task=client.get('tasks/'+tid).raise_for_status().json()
                        if task['status'] not in {'queued','running'}: break
                        time.sleep(.15)
                    telemetry=task['telemetry']
                    row=dict(index=n, start_wave=n<clients, task_id=tid,
                        correct=task['status']=='succeeded' and '3.500' in (task.get('final_response') or '')
                                and telemetry['total_tokens']==0,
                        queue_seconds=telemetry.get('queue_seconds'),execution_seconds=telemetry.get('execution_seconds'),
                        content_seconds=telemetry.get('first_content_seconds'),progress_seconds=telemetry.get('first_progress_seconds'),
                        elapsed_seconds=round(time.perf_counter()-begin,3))
                    rows.append(row)
                    if not row['correct']: raise RuntimeError(f'Quick query failed: {tid} {task["status"]}')
        started=time.monotonic()
        with ThreadPoolExecutor(max_workers=clients) as pool:
            list(pool.map(submit,range(clients)))
        duration=time.monotonic()-started
        def summary(group):
            out={'samples':len(group)}
            for key in ('queue_seconds','execution_seconds','content_seconds','progress_seconds','elapsed_seconds'):
                values=sorted(r[key] for r in group if r[key] is not None)
                out[key]={'observed':len(values),'p50':values[math.ceil(len(values)*.5)-1],
                          'p95':values[math.ceil(len(values)*.95)-1]} if values else None
            return out
        result=dict(clients=clients,correct=sum(r['correct'] for r in rows),throughput=len(rows)/duration,
                    combined=summary(rows),start_wave=summary([r for r in rows if r['start_wave']]),
                    warm=summary([r for r in rows if not r['start_wave']]))
        print(json.dumps(result,ensure_ascii=True),flush=True)
        return result
    finally:
        (workspace/'measurements.json').write_text(json.dumps(rows,indent=2),encoding='utf8')
        stop.set();coordinator.join();server.should_exit=True;api_thread.join();sock.close()


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--samples',type=int,default=100)
    parser.add_argument('--clients',type=int,nargs='+',default=[1,2,4])
    args=parser.parse_args()
    if min(args.clients)<1 or max(args.clients)>args.samples or len(set(args.clients))!=len(args.clients):
        parser.error('Provide distinct positive client counts no larger than samples.')
    root=ROOT/'.runtime'/('request-latency-'+uuid4().hex)
    root.mkdir(parents=True)
    os.environ.update(DS_WORKSPACE=str(root),PLATFORM_ENABLED='false',DB_ENABLED='false',API_KEY='',WORKER_MODE='single')
    from src.build_info import source_fingerprint
    fingerprint=source_fingerprint()
    print(root,flush=True)
    results=[run_group(root,n,args.samples) for n in args.clients]
    (root/'summary.json').write_text(json.dumps(dict(implementation=fingerprint,source_unchanged=fingerprint==source_fingerprint(),
        scope='loopback HTTP, synthetic CSV, file-backed ledger, 1 warm Worker, 150ms polling',
        groups=results),indent=2),encoding='utf8')
