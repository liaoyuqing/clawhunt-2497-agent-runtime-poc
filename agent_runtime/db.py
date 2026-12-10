"""数据库引擎、会话工厂与出网守卫内部端点。"""
from __future__ import annotations

import os

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import Session, sessionmaker

from .egress import EgressGuard


def make_engine(database_url: str) -> Engine:
    if not database_url or not database_url.strip():
        raise ValueError("database_url 不能为空")
    return create_engine(database_url, pool_pre_ping=True, future=True)


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False, future=True)


def database_url_from_env(env: dict[str, str] | None = None) -> str:
    source = os.environ if env is None else env
    url = (source.get("DATABASE_URL") or "").strip()
    if not url:
        raise ValueError("DATABASE_URL 未设置")
    return url


def egress_guard_for(database_url: str) -> EgressGuard:
    """构造只放行数据库端点、其余一律拦截的出网守卫。"""
    endpoints: list[tuple[str, int]] = []
    if database_url:
        url = make_url(database_url)
        if url.host:
            endpoints.append((url.host, url.port or 5432))
    return EgressGuard(internal_endpoints=endpoints)


__all__ = [
    "database_url_from_env",
    "egress_guard_for",
    "make_engine",
    "make_session_factory",
]
