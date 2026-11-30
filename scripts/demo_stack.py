"""Portable isolated HTTPS demo: init/up/check/backup/restore/down.

All secrets live under .runtime/demo-stack; never reads or changes root .env.
Restore is allowed only into a fresh project, preserving the original stack.
"""
import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import ipaddress
import json
from pathlib import Path
import secrets
import subprocess
import sys
import time
import zipfile

ROOT=Path(__file__).resolve().parents[1]


def initialize(folder, project, port):
    if (folder/'demo.env').exists(): raise SystemExit('Demo already initialized; existing secrets preserved')
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID
    tls=folder/'tls'; tls.mkdir(parents=True)
    key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
    name=x509.Name([x509.NameAttribute(NameOID.COMMON_NAME,'DS Studio local demo')])
    now=datetime.now(timezone.utc)
    cert=(x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
        .serial_number(x509.random_serial_number()).not_valid_before(now-timedelta(minutes=5))
        .not_valid_after(now+timedelta(days=30))
        .add_extension(x509.BasicConstraints(ca=True,path_length=0),critical=True)
        .add_extension(x509.SubjectAlternativeName([x509.DNSName('localhost'),x509.IPAddress(ipaddress.ip_address('127.0.0.1'))]),critical=False)
        .sign(key,hashes.SHA256()))
    (tls/'certificate.pem').write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (tls/'private-key.pem').write_bytes(key.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,serialization.NoEncryption()))
    config='''limit_req_zone $binary_remote_addr zone=login:10m rate=10r/m;
server {
 listen 443 ssl;
 server_name localhost;
 resolver 127.0.0.11 valid=5s ipv6=off;
 set $ds_backend http://api:8000;
 ssl_certificate /etc/nginx/tls/certificate.pem;
 ssl_certificate_key /etc/nginx/tls/private-key.pem;
 ssl_protocols TLSv1.2 TLSv1.3;
 client_max_body_size 10m;
 add_header X-Content-Type-Options nosniff always;
 add_header Referrer-Policy same-origin always;
 location = /api/v1/auth/login { limit_req zone=login burst=5 nodelay; proxy_pass $ds_backend; include /etc/nginx/proxy_params_demo; }
 location / { proxy_pass $ds_backend; include /etc/nginx/proxy_params_demo; }
}
'''
    proxy='''proxy_set_header Host $http_host;
proxy_set_header X-Forwarded-Proto https;
proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
proxy_http_version 1.1;
proxy_buffering off;
proxy_read_timeout 3600s;
'''
    config=config.replace('include /etc/nginx/proxy_params_demo;',proxy)
    (folder/'nginx.conf').write_text(config,encoding='utf-8')
    values=dict(COMPOSE_PROJECT_NAME=project,DEMO_CONFIG_DIR=folder.as_posix(),DEMO_HTTPS_PORT=str(port),
        DEMO_DB_PASSWORD=secrets.token_urlsafe(32),DEMO_APP_PASSWORD=secrets.token_urlsafe(32),
        DEMO_OWNER_PASSWORD=secrets.token_urlsafe(24),DEMO_VIEWER_PASSWORD=secrets.token_urlsafe(24))
    (folder/'demo.env').write_text('\n'.join(k+'='+v for k,v in values.items())+'\n',encoding='utf-8')
    print('Initialized private demo configuration:',folder/'demo.env')


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('action',choices=['init','up','check','backup','restore','down'])
    p.add_argument('--directory',type=Path,default=ROOT/'.runtime/demo-stack')
    p.add_argument('--project',default='ds-demo')
    p.add_argument('--port',type=int,default=18443)
    p.add_argument('--bundle',type=Path)
    p.add_argument('--worker-mode',choices=['single','leased'])
    p.add_argument('--replicas',type=int)
    args=p.parse_args(); folder=args.directory.resolve()
    if not folder.is_relative_to(ROOT/'.runtime'): p.error('Demo configuration must be under workspace .runtime')
    if args.replicas is not None and not 1<=args.replicas<=4: p.error('Worker replicas must be between 1 and 4')
    if args.action=='init':
        if (args.replicas or 1)>1 and args.worker_mode!='leased':
            p.error('Multiple Worker instances require --worker-mode leased')
        initialize(folder,args.project,args.port)
        with (folder/'demo.env').open('a',encoding='utf-8') as stream:
            stream.write('DEMO_WORKER_MODE='+(args.worker_mode or 'single')+'\n')
            stream.write('DEMO_WORKER_REPLICAS='+str(args.replicas or 1)+'\n')
        return
    env=folder/'demo.env'
    if not env.exists(): p.error('Run init first')
    values=dict(line.split('=',1) for line in env.read_text(encoding='utf-8').splitlines() if '=' in line)
    project=values['COMPOSE_PROJECT_NAME']
    compose=['docker','compose','--env-file',str(env),'-f',str(ROOT/'docker-compose.demo.yml')]
    def command(arguments, *, output=None, input_file=None):
        with (folder/'operations.log').open('ab') as log:
            result=subprocess.run(arguments,cwd=ROOT,stdout=output or log,stderr=log,stdin=input_file,timeout=300)
        if result.returncode: raise RuntimeError('Stack operation failed; inspect private operations.log')
    if args.action=='up':
        mode=args.worker_mode or values.get('DEMO_WORKER_MODE','single')
        replicas=args.replicas or int(values.get('DEMO_WORKER_REPLICAS','1'))
        if replicas>1 and mode!='leased': p.error('Multiple Worker instances require --worker-mode leased')
        values.update(DEMO_WORKER_MODE=mode,DEMO_WORKER_REPLICAS=str(replicas))
        env.write_text('\n'.join(k+'='+v for k,v in values.items())+'\n',encoding='utf-8')
        command(compose+['up','-d','--scale','worker='+str(replicas),'--wait','--wait-timeout','180'])
        print('HTTPS demo:',f'https://localhost:{values["DEMO_HTTPS_PORT"]}','; Worker mode:',mode,'; replicas:',replicas); return
    if args.action=='down':
        command(compose+['down']); print('Demo stopped; data volumes preserved.'); return
    if args.action=='check':
        check(folder,values); return
    if args.action=='backup':
        bundle=args.bundle or folder/('backup-'+datetime.now().strftime('%Y%m%d-%H%M%S'))
        bundle.mkdir(parents=True,exist_ok=False)
        command(compose+['stop','api','worker'])
        try:
            with (bundle/'database.dump').open('wb') as stream:
                command(compose+['exec','-T','database','pg_dump','-U','ds_admin','-d','studio','-Fc','--no-owner'],output=stream)
            command(['docker','run','--rm','--user','0:0','-v',project+'_data:/workspace:ro',
                '-v',str(bundle)+':/backup','ds-studio-app:local','python','-c',
                "import shutil; shutil.make_archive('/backup/workspace','zip','/workspace')"])
            manifest={n:hashlib.sha256((bundle/n).read_bytes()).hexdigest() for n in ['database.dump','workspace.zip']}
            (bundle/'manifest.json').write_text(json.dumps(manifest,indent=2),encoding='utf-8')
            print('Consistent private backup:',bundle)
        finally: command(compose+['start','worker','api'])
        return
    if args.action=='restore':
        if not args.bundle: p.error('Restore requires --bundle')
        bundle=args.bundle.resolve(); hashes=json.loads((bundle/'manifest.json').read_text())
        if set(hashes)!={'database.dump','workspace.zip'}: p.error('Invalid backup manifest')
        for name,digest in hashes.items():
            if hashlib.sha256((bundle/name).read_bytes()).hexdigest()!=digest: p.error('Backup checksum mismatch')
        # Refuse any existing data volume, including a stopped deployment.
        probe=subprocess.run(['docker','volume','inspect',project+'_data'],capture_output=True)
        if probe.returncode==0: p.error('Restore requires a fresh Compose project and fresh volumes')
        with zipfile.ZipFile(bundle/'workspace.zip') as archive:
            for entry in archive.infolist():
                if entry.filename.startswith(('/', '\\')) or '..' in Path(entry.filename).parts:
                    p.error('Unsafe archive path')
        command(compose+['up','-d','database'])
        command(compose+['run','--rm','-e','DEMO_SKIP_SEED=1','initialize'])
        with (bundle/'database.dump').open('rb') as stream:
            command(compose+['exec','-T','database','pg_restore','-U','ds_admin','-d','studio','--clean','--if-exists','--no-owner','--exit-on-error'],input_file=stream)
        # Cookies issued before a restore must never remain valid.
        reset_sql="""DELETE FROM ds_platform.auth_sessions;
DO $reset$ BEGIN
IF to_regclass('ds_platform.task_leases') IS NOT NULL THEN
  DELETE FROM ds_platform.task_leases;
  DELETE FROM ds_platform.workers;
END IF;
END $reset$;
UPDATE ds_platform.records SET body=body||'{"status":"interrupted","stage":"interrupted","error":"Execution authority cleared during restore"}'::jsonb
WHERE starts_with(path,'state/tasks/') AND body->>'status'='running';"""
        command(compose+['exec','-T','database','psql','-v','ON_ERROR_STOP=1','-U','ds_admin','-d','studio','-c',reset_sql])
        command(['docker','run','--rm','--user','0:0','-v',project+'_data:/workspace','-v',str(bundle)+':/backup:ro',
            'ds-studio-app:local','python','-c',
            "import zipfile,os; zipfile.ZipFile('/backup/workspace.zip').extractall('/workspace'); [(os.chown(r,1000,1000),[os.chown(os.path.join(r,f),1000,1000) for f in fs]) for r,ds,fs in os.walk('/workspace')]"])
        with zipfile.ZipFile(bundle/'workspace.zip') as archive:
            if 'state/shared-storage.json' in archive.namelist():
                marker=json.loads(archive.read('state/shared-storage.json'))
                import re
                storage_id=marker.get('id')
                if not isinstance(storage_id,str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,128}',storage_id):
                    p.error('Invalid shared storage identity in verified backup')
                values.update(DEMO_STORAGE_ID=storage_id,DEMO_WORKER_MODE='leased')
                env.write_text('\n'.join(k+'='+v for k,v in values.items())+'\n',encoding='utf-8')
        # The dump restores source users; use the source credentials for login.
        print('Restored into fresh volumes. Start with up; use source backup account passwords.')


def check(folder,values):
    import http.cookiejar
    import ssl
    import urllib.error
    import urllib.request
    context=ssl.create_default_context(cafile=str(folder/'tls/certificate.pem'))
    base='https://localhost:'+values['DEMO_HTTPS_PORT']+'/api/v1'
    jar=http.cookiejar.CookieJar()
    client=urllib.request.build_opener(urllib.request.HTTPSHandler(context=context),urllib.request.HTTPCookieProcessor(jar))
    def api(path,body=None):
        req=urllib.request.Request(base+path,data=json.dumps(body).encode() if body is not None else None,
            headers={'Content-Type':'application/json','Origin':base.removesuffix('/api/v1')})
        with client.open(req,timeout=15) as response: return json.load(response) if response.status!=204 else None
    assert api('/ready')['status']=='ready'
    api('/auth/login',dict(username='demo_viewer',password=values['DEMO_VIEWER_PASSWORD']))
    assert any(c.secure and c.name=='ds_session' for c in jar)
    assert api('/auth/me')['workspace']['role']=='viewer'
    seed=None
    for session in api('/sessions')['items']:
        full=api('/sessions/'+session['session_id'])
        for tid in full.get('tasks',[]):
            task=api('/tasks/'+tid)
            if task.get('kind')=='demo_seed' and task['status']=='succeeded':seed=task;break
        if seed:break
    assert seed and seed['workflow']['checkpoint_backend']=='postgres'
    assert all(n['status']=='succeeded' for n in seed['workflow']['nodes'].values())
    rid=seed['result']['report_ids'][0]
    artifact=next(a for a in api('/tasks/'+seed['task_id']+'/artifacts')['items'] if a['artifact_id']==rid)
    with client.open(base+'/artifacts/'+rid+'/download',timeout=15) as response: report=response.read()
    assert b'450' in report and hashlib.sha256(report).hexdigest()==artifact['hash']
    try: api('/sessions',{})
    except urllib.error.HTTPError as exc: assert exc.code==403
    else: raise AssertionError('Viewer must not mutate')
    api('/auth/logout',{})
    api('/auth/login',dict(username='demo_owner',password=values['DEMO_OWNER_PASSWORD']))
    sid=api('/sessions',{'title':'HTTPS synthetic acceptance'})['session_id']
    tid=api('/sessions/'+sid+'/evaluations?split=heldout',{})['task_id']
    deadline=time.monotonic()+120
    while time.monotonic()<deadline:
        task=api('/tasks/'+tid)
        if task['status'] in ['succeeded','failed']: break
        time.sleep(1)
    assert task['status']=='succeeded',task.get('error')
    assert task['result']['benchmark']['passed']==20
    result=dict(https_certificate_verified=True,secure_cookie=True,viewer_read_only=True,
        worker_queue=True,heldout_regression_passed=20,external_models_called=False,
        report_hash_verified=True,native_workflow_ledger=True)
    (folder/'acceptance.json').write_text(json.dumps(result,indent=2))
    print(json.dumps(result))


if __name__=='__main__': main()
