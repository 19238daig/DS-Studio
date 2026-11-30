"""Explicit administrator binding of an external OAuth identity to local RBAC."""
import argparse
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--subject', required=True)
    parser.add_argument('--username', required=True)
    parser.add_argument('--workspace', default='default')
    args = parser.parse_args()
    from src.config import get_settings
    import psycopg
    s = get_settings()
    if not s.mcp_issuer_url:
        parser.error('Configure MCP_ISSUER_URL first')
    with psycopg.connect(host=s.platform_db_host or s.db_host, port=s.platform_db_port or s.db_port,
        dbname=s.platform_db_name or s.db_name, user=s.db_admin_user,
        password=s.db_admin_password.get_secret_value()) as conn:
        row = conn.execute('SELECT u.id FROM ds_platform.users u JOIN ds_platform.memberships m ON m.user_id=u.id '
            'WHERE u.username=%s AND m.workspace_id=%s', (args.username,args.workspace)).fetchone()
        if row is None:
            raise SystemExit('User must already have workspace membership')
        conn.execute('INSERT INTO ds_platform.oauth_bindings VALUES (%s,%s,%s,%s) '
            'ON CONFLICT(issuer,subject,workspace_id) DO UPDATE SET user_id=EXCLUDED.user_id',
            (s.mcp_issuer_url,args.subject,args.workspace,row[0]))
    print('OAuth identity bound; existing workspace role remains authoritative.')
