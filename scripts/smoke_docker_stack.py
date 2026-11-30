"""Isolated Compose acceptance. Uses synthetic files, no model calls or live DB.

Requires a built ds-studio-app:local and ds-analysis:local. Cleans only its
own generated Compose project and sandbox volume; retains its evidence files.
"""
import json
from pathlib import Path
import subprocess
import time
import urllib.request
import uuid


def main():
    root=Path(__file__).resolve().parents[1]
    token=uuid.uuid4().hex[:10]
    project='ds-upgrade-smoke-'+token
    directory=root/'.runtime/project-upgrade-20261104'/project
    data=directory/'data'
    for name in ('state','input','KB','report','memory','script_output'):
        (data/name).mkdir(parents=True,exist_ok=True)
    env=directory/'smoke.env'
    env.write_text('\n'.join(['API_KEY=','DB_ENABLED=false','PLATFORM_ENABLED=false','EMBEDDING_BACKEND=local',
        'WARM_EXECUTOR=false','DS_HTTP_PORT=18080','DS_DATA_ROOT='+data.as_posix(),
        'DS_SANDBOX_VOLUME='+project+'-sandbox'])+'\n',encoding='utf-8')
    compose=['docker','compose','--env-file',str(env),'-p',project]
    log=directory/'compose.log'
    def command(args):
        result=subprocess.run(args,cwd=root,capture_output=True,text=True,encoding='utf-8',errors='replace',timeout=180)
        with log.open('a',encoding='utf-8') as stream:stream.write(result.stdout+result.stderr)
        if result.returncode:raise RuntimeError('Compose acceptance command failed; see '+str(log))
        return result.stdout
    def api(path,body=None):
        req=urllib.request.Request('http://127.0.0.1:18080'+path,
            data=json.dumps(body).encode() if body is not None else None,headers={'Content-Type':'application/json'})
        with urllib.request.urlopen(req,timeout=5) as response:return json.load(response)
    try:
        command(compose+['up','-d','--no-build'])
        deadline=time.monotonic()+120
        while time.monotonic()<deadline:
            try:
                if api('/api/v1/ready')['status']=='ready':break
            except Exception:pass
            time.sleep(1)
        else:raise RuntimeError('Container readiness deadline exceeded')
        sid=api('/api/v1/sessions',{'title':'Synthetic Docker acceptance'})['session_id']
        tid=api('/api/v1/sessions/'+sid+'/evaluations?split=heldout',{})['task_id']
        deadline=time.monotonic()+90
        while time.monotonic()<deadline:
            task=api('/api/v1/tasks/'+tid)
            if task['status'] in ('succeeded','failed','cancelled'):break
            time.sleep(1)
        assert task['status']=='succeeded',task.get('error')
        report=task['result']['benchmark'];assert report['passed']==report['total']==20
        api_id=command(compose+['ps','-q','api']).strip()
        mounts=json.loads(command(['docker','inspect','--format','{{json .Mounts}}',api_id]))
        assert all(m['Destination']!='/var/run/docker.sock' for m in mounts)
        sandbox=command(compose+['exec','-T','worker','python','/app/scripts/smoke_container_sandbox.py'])
        assert '"sandbox_verified": true' in sandbox,sandbox
        result=dict(api_ready=True,worker_queue=True,heldout_passed=20,api_without_docker_socket=True,
                    real_nested_sandbox=True,models_called=False)
        (directory/'result.json').write_text(json.dumps(result,indent=2),encoding='utf-8')
        print(json.dumps(result))
    finally:
        try:command(compose+['logs','--no-color','--tail','40'])
        finally:command(compose+['down','--volumes','--remove-orphans'])


if __name__=='__main__':main()
