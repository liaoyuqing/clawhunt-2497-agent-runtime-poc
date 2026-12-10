"""pytest 夹具：PostgreSQL 16 测试库 + 场景支架。"""
from __future__ import annotations

from typing import Iterator

import pytest
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from agent_runtime.harness import Harness
from agent_runtime.models import Base
from tests.dbutil import database_url, ensure_database


@pytest.fixture(scope="session")
def database_dsn() -> str:
    url = database_url()
    ensure_database(url)
    return url


@pytest.fixture(scope="session")
def engine(database_dsn: str) -> Iterator[Engine]:
    eng = create_engine(database_dsn, pool_pre_ping=True, future=True)
    Base.metadata.create_all(eng)
    yield eng
    eng.dispose()


@pytest.fixture(scope="session")
def session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False, future=True)


@pytest.fixture()
def harness(session_factory: sessionmaker[Session], database_dsn: str) -> Iterator[Harness]:
    harness = Harness(session_factory, database_url=database_dsn)
    harness.reset()
    yield harness
    harness.reset()
