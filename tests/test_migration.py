"""Alembic 迁移可升级/降级，三表字段与约束齐全。"""
from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text

from tests.dbutil import database_url, ensure_database, scratch_database_url

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.infra
def test_migration_upgrade_and_downgrade() -> None:
    base_url = database_url()
    ensure_database(base_url)
    scratch = scratch_database_url(base_url, f"mig_{uuid.uuid4().hex[:8]}")
    ensure_database(scratch)

    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "alembic"))
    # Alembic 的 Config 走 configparser 插值：URL 里的 %xx（如密码含 # 时的 %23）要写成 %%
    config.set_main_option("sqlalchemy.url", scratch.replace("%", "%%"))

    engine = create_engine(scratch, future=True)
    try:
        command.upgrade(config, "head")
        inspector = inspect(engine)
        tables = set(inspector.get_table_names())
        assert {"agent_run", "agent_run_step", "review_queue"} <= tables

        run_columns = {column["name"] for column in inspector.get_columns("agent_run")}
        # 需求写死的 9 列 + 平台通用 5 列，多一列都算 schema 偏离。
        assert run_columns == {
            "id",
            "run_id",
            "agent_id",
            "initiator_id",
            "org_id",
            "site_id",
            "status",
            "started_at",
            "finished_at",
            "total_tokens",
            "created_at",
            "created_by",
            "updated_at",
            "deleted_at",
        }

        step_columns = {column["name"] for column in inspector.get_columns("agent_run_step")}
        # 需求 7 列 + 平台通用 7 列（含 org_id / site_id / created_by），多一列都算 schema 偏离。
        assert step_columns == {
            "id",
            "run_id",
            "org_id",
            "site_id",
            "seq",
            "tool_name",
            "input_summary",
            "output_summary",
            "latency_ms",
            "result",
            "created_at",
            "created_by",
            "updated_at",
            "deleted_at",
        }
        step_indexes = {index["name"] for index in inspector.get_indexes("agent_run_step")}
        assert {"ix_agent_run_step_scope", "ix_agent_run_step_run", "ix_agent_run_step_tool"} <= step_indexes

        with engine.connect() as connection:
            version = connection.execute(text("select version_num from alembic_version")).scalar_one()
        assert version == "0001"

        queue_columns = {column["name"] for column in inspector.get_columns("review_queue")}
        assert {"run_id", "initiator_id", "org_id", "site_id", "content", "status"} <= queue_columns

        command.downgrade(config, "base")
        remaining = set(inspect(engine).get_table_names())
        assert {"agent_run", "agent_run_step", "review_queue"}.isdisjoint(remaining)
    finally:
        engine.dispose()
