"""agent_run / agent_run_step / review_queue

两张审计表严格按需求列清单建列：agent_run 为需求 9 列 + 平台通用 5 列，
agent_run_step 为需求 7 列 + 平台通用 7 列（id / org_id / site_id / created_at / created_by / updated_at / deleted_at）；
agent_run_step 的 org_id、site_id 沿用所属 agent_run，created_by 取 agent_run.initiator_id（发起人）。
终止原因不进 agent_run，而是落在 agent_run_step 的 result / input_summary / output_summary 上。

Revision ID: 0001
Revises:
Create Date: 2026-12-10
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "agent_run",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("agent_id", sa.String(length=64), nullable=False),
        sa.Column("initiator_id", sa.String(length=64), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("site_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("total_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("created_by", sa.String(length=64), nullable=False, server_default="system"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("run_id", name="uq_agent_run_run_id"),
    )
    op.create_index("ix_agent_run_org_site_started", "agent_run", ["org_id", "site_id", "started_at"])

    op.create_table(
        "agent_run_step",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("run_id", sa.Uuid(), sa.ForeignKey("agent_run.run_id", ondelete="CASCADE"), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("site_id", sa.Uuid(), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("tool_name", sa.String(length=64), nullable=False),
        sa.Column("input_summary", sa.Text(), nullable=False),
        sa.Column("output_summary", sa.Text(), nullable=False),
        sa.Column("latency_ms", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("result", sa.String(length=16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("created_by", sa.String(length=64), nullable=False, server_default="system"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("run_id", "seq", name="uq_agent_run_step_run_seq"),
    )
    op.create_index("ix_agent_run_step_scope", "agent_run_step", ["org_id", "site_id"])
    op.create_index("ix_agent_run_step_run", "agent_run_step", ["run_id"])
    op.create_index("ix_agent_run_step_tool", "agent_run_step", ["tool_name"])

    op.create_table(
        "review_queue",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("site_id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), sa.ForeignKey("agent_run.run_id", ondelete="SET NULL"), nullable=True),
        sa.Column("initiator_id", sa.String(length=64), nullable=False, server_default="system"),
        sa.Column("company_id", sa.String(length=64), nullable=False),
        sa.Column("draft_type", sa.String(length=32), nullable=False, server_default="followup"),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="pending"),
        sa.Column("source", sa.String(length=32), nullable=False, server_default="agent_runtime"),
        sa.Column("review_note", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("created_by", sa.String(length=64), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_review_queue_scope_status", "review_queue", ["org_id", "site_id", "status"])
    op.create_index("ix_review_queue_run", "review_queue", ["run_id"])


def downgrade() -> None:
    op.drop_table("review_queue")
    op.drop_table("agent_run_step")
    op.drop_table("agent_run")
