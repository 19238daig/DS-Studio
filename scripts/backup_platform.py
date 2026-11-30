"""Private PostgreSQL platform snapshot. Does not copy datasets or binaries.

Stop services before restoring. Keep input/KB/report/script_output directories
in a separate filesystem backup; this file contains password hashes.
"""
import argparse
import hashlib
import json
from pathlib import Path
import sys
from datetime import datetime, timezone
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from psycopg.types.json import Jsonb
from src.storage import Store


def checksum(payload):
    return hashlib.sha256(json.dumps(payload,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--output')
    parser.add_argument('--check',type=Path)
    parser.add_argument('--restore',type=Path)
    parser.add_argument('--confirm-replace-platform-metadata',action='store_true')
    args=parser.parse_args()
    if args.check or args.restore:
        bundle=json.loads((args.check or args.restore).read_text(encoding='utf-8'))
        if checksum(bundle['payload'])!=bundle['sha256']:
            raise SystemExit('Snapshot checksum mismatch')
        if bundle['payload']['version'] not in (1,2,3):
            raise SystemExit('Unsupported snapshot version')
        if args.check:
            print('Snapshot checksum verified; records:',len(bundle['payload']['records']));return
    store=Store()
    if not store.platform:raise SystemExit('Platform PostgreSQL is not enabled')
    if args.restore:
        if not args.confirm_replace_platform_metadata:
            raise SystemExit('Restore requires --confirm-replace-platform-metadata')
        from src.leases import worker_status
        if worker_status(store)['ready']:
            raise SystemExit('Stop API/Worker and wait for the heartbeat to expire before restore')
        data=bundle['payload']
        with store.platform.connection() as conn:
            available={name:conn.execute('SELECT to_regclass(%s)',('ds_platform.'+name,)).fetchone()[0] is not None
                       for name in ['task_leases','task_events','cluster_storage','workers']}
            if available['task_leases'] and conn.execute(
                "SELECT EXISTS(SELECT 1 FROM ds_platform.task_leases WHERE state='active' AND lease_until>clock_timestamp())").fetchone()[0]:
                raise SystemExit('Stop all Workers and wait for execution leases to expire before restore')
            for name in ['task_events','cluster_storage']:
                if data.get(name) and not available[name]:
                    raise SystemExit('Apply the additive lease migration before restoring lease metadata')
            for name,present in available.items():
                if present:conn.execute('DELETE FROM ds_platform.'+name)
            has_oauth=conn.execute("SELECT to_regclass('ds_platform.oauth_bindings')").fetchone()[0] is not None
            if data.get('oauth_bindings') and not has_oauth:
                raise SystemExit('Apply the additive platform OAuth migration before restoring identity bindings')
            tables=['auth_sessions',*(['oauth_bindings'] if has_oauth else []),'memberships','users','workspaces','records']
            for table in tables:
                conn.execute('DELETE FROM ds_platform.'+table)
            for row in data['users']:
                conn.execute('INSERT INTO ds_platform.users(id,username,password_hash,platform_admin) VALUES (%s,%s,%s,%s)',row)
            for wid,name,sources in data['workspaces']:
                conn.execute('INSERT INTO ds_platform.workspaces VALUES (%s,%s,%s)',(wid,name,Jsonb(sources)))
            for row in data['memberships']:
                conn.execute('INSERT INTO ds_platform.memberships VALUES (%s,%s,%s)',row)
            for row in data.get('oauth_bindings',[]):
                conn.execute('INSERT INTO ds_platform.oauth_bindings VALUES (%s,%s,%s,%s)',row)
            for path,body in data['records']:
                if path.startswith('state/tasks/') and body.get('status')=='running':
                    body=dict(body,status='interrupted',stage='interrupted',result=None,final_response=None,
                              error='Execution authority was cleared during restore')
                conn.execute('INSERT INTO ds_platform.records(path,body) VALUES (%s,%s)',(path,Jsonb(body)))
            for tid,seq,body in data.get('task_events',[]):
                conn.execute('INSERT INTO ds_platform.task_events VALUES (%s,%s,%s)',(tid,seq,Jsonb(body)))
            for row in data.get('cluster_storage',[]):
                conn.execute('INSERT INTO ds_platform.cluster_storage VALUES (%s,%s)',row)
        print('Platform metadata restored atomically. All existing login cookies invalidated.');return
    with store.platform.connection() as conn:
        conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        has_oauth=conn.execute("SELECT to_regclass('ds_platform.oauth_bindings')").fetchone()[0] is not None
        available={name:conn.execute('SELECT to_regclass(%s)',('ds_platform.'+name,)).fetchone()[0] is not None
                   for name in ['task_events','cluster_storage']}
        data=dict(version=3,created_at=datetime.now(timezone.utc).isoformat(),
            records=conn.execute('SELECT path,body FROM ds_platform.records ORDER BY path').fetchall(),
            users=conn.execute('SELECT id,username,password_hash,platform_admin FROM ds_platform.users ORDER BY id').fetchall(),
            workspaces=conn.execute('SELECT id,name,sources FROM ds_platform.workspaces ORDER BY id').fetchall(),
            memberships=conn.execute('SELECT workspace_id,user_id,role FROM ds_platform.memberships ORDER BY workspace_id,user_id').fetchall(),
            oauth_bindings=conn.execute('SELECT issuer,subject,workspace_id,user_id FROM ds_platform.oauth_bindings ORDER BY issuer,subject,workspace_id').fetchall() if has_oauth else [],
            task_events=conn.execute('SELECT task_id,seq,body FROM ds_platform.task_events ORDER BY task_id,seq').fetchall() if available['task_events'] else [],
            cluster_storage=conn.execute('SELECT id,nonce FROM ds_platform.cluster_storage ORDER BY id').fetchall() if available['cluster_storage'] else [])
    output=Path(args.output) if args.output else store.root/'.runtime/backups'/('platform-'+datetime.now().strftime('%Y%m%d-%H%M%S')+'.json')
    output.parent.mkdir(parents=True,exist_ok=True)
    output.write_text(json.dumps(dict(payload=data,sha256=checksum(data)),ensure_ascii=False,indent=2),encoding='utf-8')
    print('Private platform snapshot:',output)
    print('Records:',len(data['records']),'; binary files and .env are excluded')


if __name__=='__main__':main()
