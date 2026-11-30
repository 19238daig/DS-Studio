"""Explicit additive migration for official PostgreSQL LangGraph checkpoints."""
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def setup(settings, *, admin=True):
    import psycopg
    from psycopg import sql
    from psycopg.rows import dict_row
    from langgraph.checkpoint.postgres import PostgresSaver
    with psycopg.connect(host=settings.platform_db_host or settings.db_host,
        port=settings.platform_db_port or settings.db_port,
        dbname=settings.platform_db_name or settings.db_name,
        user=settings.db_admin_user if admin else settings.platform_db_user,
        password=(settings.db_admin_password if admin else settings.platform_db_password).get_secret_value(),
        autocommit=True, prepare_threshold=0, row_factory=dict_row) as conn:
        conn.execute('CREATE SCHEMA IF NOT EXISTS ds_checkpoints')
        conn.execute('SET search_path=ds_checkpoints,pg_catalog')
        PostgresSaver(conn).setup()
        if settings.platform_db_user:
            conn.execute(sql.SQL('GRANT USAGE ON SCHEMA ds_checkpoints TO {}').format(sql.Identifier(settings.platform_db_user)))
            conn.execute(sql.SQL('GRANT SELECT,INSERT,UPDATE,DELETE ON ALL TABLES IN SCHEMA ds_checkpoints TO {}').format(sql.Identifier(settings.platform_db_user)))


if __name__ == '__main__':
    from src.config import get_settings
    setup(get_settings())
    print('Native checkpoint schema migrated; business tables unchanged.')
