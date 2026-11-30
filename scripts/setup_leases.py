"""Explicit additive lease migration; never rewrites .env or business tables."""
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def setup(settings):
    import psycopg
    from psycopg import sql
    from src.platform_db import MIGRATION
    with psycopg.connect(host=settings.platform_db_host or settings.db_host,
        port=settings.platform_db_port or settings.db_port,
        dbname=settings.platform_db_name or settings.db_name,
        user=settings.db_admin_user, password=settings.db_admin_password.get_secret_value(),
        connect_timeout=5) as conn:
        conn.execute(MIGRATION)
        role = settings.platform_db_user
        if not role:
            raise ValueError('PLATFORM_DB_USER must identify the runtime DML role')
        conn.execute(sql.SQL('GRANT USAGE ON SCHEMA ds_platform TO {}').format(sql.Identifier(role)))
        conn.execute(sql.SQL('GRANT SELECT,INSERT,UPDATE,DELETE ON ALL TABLES IN SCHEMA ds_platform TO {}').format(sql.Identifier(role)))


if __name__ == '__main__':
    from src.config import get_settings
    setup(get_settings())
    print('Additive lease schema migrated; runtime role granted metadata DML.')
