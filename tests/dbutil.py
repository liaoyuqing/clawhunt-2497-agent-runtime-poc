"""测试库准备：按 DATABASE_URL 建库与建表。"""
from __future__ import annotations

import os

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url


def database_url(env_name: str = "DATABASE_URL") -> str:
    url = (os.environ.get(env_name) or "").strip()
    if not url:
        raise RuntimeError(f"未设置 {env_name}：请指向一个可写的 PostgreSQL 16 测试库（见 README）")
    return url


def ensure_database(url: str) -> None:
    parsed = make_url(url)
    admin_url = parsed.set(database="postgres")
    admin = create_engine(admin_url, isolation_level="AUTOCOMMIT", future=True)
    try:
        with admin.connect() as connection:
            exists = connection.execute(
                text("select 1 from pg_database where datname = :name"), {"name": parsed.database}
            ).scalar()
            if not exists:
                connection.execute(text(f'CREATE DATABASE "{parsed.database}"'))
    finally:
        admin.dispose()


def scratch_database_url(url: str, suffix: str) -> str:
    parsed = make_url(url)
    return parsed.set(database=f"{parsed.database}_{suffix}").render_as_string(hide_password=False)
