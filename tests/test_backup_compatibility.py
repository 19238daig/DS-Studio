import json
import sys
import psycopg
import pytest
from src.config import Settings
from src.storage import Store
from src.platform_db import MIGRATION
from test_database_core import isolated_postgres


def test_legacy_platform_snapshot_restore_and_tamper_rejection(tmp_path,isolated_postgres,monkeypatch):
    from scripts import backup_platform as backup
    cfg=isolated_postgres
    with psycopg.connect(**cfg) as conn:
        conn.execute(MIGRATION)
        conn.execute('DROP TABLE ds_platform.oauth_bindings')
    store=Store(Settings(workspace=tmp_path,platform_enabled=True,platform_db_host=cfg['host'],
        platform_db_port=cfg['port'],platform_db_name=cfg['dbname'],platform_db_user=cfg['user']))
    monkeypatch.setattr(backup,'Store',lambda:store)
    store.write_json('state/indexes/backup-test.json',{'version':1})
    path=tmp_path/'snapshot.json'
    monkeypatch.setattr(sys,'argv',['backup_platform.py','--output',str(path)])
    backup.main()
    data=json.loads(path.read_text(encoding='utf-8'))
    assert data['payload']['version']==3 and data['payload']['oauth_bindings']==[]
    store.write_json('state/indexes/backup-test.json',{'version':2})
    monkeypatch.setattr(sys,'argv',['backup_platform.py','--restore',str(path),'--confirm-replace-platform-metadata'])
    backup.main()
    assert store.read_json('state/indexes/backup-test.json')=={'version':1}
    data['payload']['records']=[]
    path.write_text(json.dumps(data),encoding='utf-8')
    with pytest.raises(SystemExit,match='checksum'):
        backup.main()
    assert store.read_json('state/indexes/backup-test.json')=={'version':1}
