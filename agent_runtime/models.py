"""SQLAlchemy 2.0 模型。

三张表：agent_run / agent_run_step（审计）与 review_queue（复核队列）。
两张审计表严格按需求列清单建列，不新增语义列：
agent_run = 需求 9 列 + 平台通用 5 列（id / created_at / created_by / updated_at / deleted_at）；
agent_run_step = 需求 7 列 + 平台通用 7 列（id / org_id / site_id / created_at / created_by / updated_at / deleted_at）。
agent_run_step 的 org_id、site_id、created_by 写入时沿用所属 agent_run：org_id、site_id 原样带下，
created_by 取 agent_run.initiator_id（发起人；start_run 同时把 initiator_id 写入 agent_run.created_by）。
终止原因写在 agent_run_step 的 result 与 input/output_summary 里，agent_run 不设该列。
AgentRun.termination_reason 是只读派生属性（不是列）：它按 AC2 从本 run 的
runtime.terminate 步解析 error_code 返回，不新增列、不参与 create_table、不影响迁移列数。
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import (
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    Index,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from .termination import TERMINATE_TOOL_NAME, reason_of


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class AgentRun(Base):
    __tablename__ = "agent_run"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    run_id: Mapped[uuid.UUID] = mapped_column(Uuid, unique=True, nullable=False, default=uuid.uuid4)
    agent_id: Mapped[str] = mapped_column(String(64), nullable=False)
    initiator_id: Mapped[str] = mapped_column(String(64), nullable=False)
    org_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    site_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    total_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False, default="system")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        Index("ix_agent_run_org_site_started", "org_id", "site_id", "started_at"),
    )

    def __init__(self, **kwargs: Any) -> None:
        """id（平台主键）与 run_id（业务运行号）取同一个 uuid。

        两者同值后 session.get(AgentRun, run_id) 取到的就是这一行，
        AC2 的只读派生属性 termination_reason 因此有稳定的读取入口。
        列清单不变：仍是需求 9 列 + 平台通用 5 列，未新增任何列。
        """
        super().__init__(**kwargs)
        run_id = kwargs.get("run_id")
        if run_id is not None:
            self.id = run_id

    steps: Mapped[list["AgentRunStep"]] = relationship(
        "AgentRunStep",
        primaryjoin="AgentRun.run_id == AgentRunStep.run_id",
        order_by="AgentRunStep.seq",
        viewonly=True,
    )

    @property
    def termination_reason(self) -> str | None:
        """只读派生属性：本 run 的终止原因（AC2）。

        需求固定了 agent_run 的列清单（run_id、agent_id、initiator_id、org_id、
        site_id、status、started_at、finished_at、total_tokens），不含"终止原因"列，
        因此原因按 AC2 落在 agent_run_step 上：终止步 tool_name=runtime.terminate、
        result=terminated，output_summary 是固定四键 JSON，error_code 即原因。

        本属性只是读视图：不新增列、不参与 create_table、不影响迁移列数，
        不带 setter。它解析同一份结构化载荷，因此与 agent_run_step 行、与内存里的
        RunResult.termination_reason 三者取值恒等。
        """
        for step in self.steps:
            if step.tool_name != TERMINATE_TOOL_NAME and step.result != "terminated":
                continue
            reason = reason_of(step.output_summary)
            if reason:
                return reason
        return None


class AgentRunStep(Base):
    __tablename__ = "agent_run_step"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    run_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("agent_run.run_id", ondelete="CASCADE"), nullable=False
    )
    org_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    site_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    tool_name: Mapped[str] = mapped_column(String(64), nullable=False)
    input_summary: Mapped[str] = mapped_column(Text, nullable=False)
    output_summary: Mapped[str] = mapped_column(Text, nullable=False)
    latency_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    result: Mapped[str] = mapped_column(String(16), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False, default="system")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        UniqueConstraint("run_id", "seq", name="uq_agent_run_step_run_seq"),
        Index("ix_agent_run_step_scope", "org_id", "site_id"),
        Index("ix_agent_run_step_run", "run_id"),
        Index("ix_agent_run_step_tool", "tool_name"),
    )

    @property
    def termination_reason(self) -> str | None:
        """只读派生属性：本步的结构化终止原因；非终止/拒绝步返回 None。"""
        if self.result not in ("terminated", "denied"):
            return None
        return reason_of(self.output_summary)


class ReviewQueue(Base):
    __tablename__ = "review_queue"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    site_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("agent_run.run_id", ondelete="SET NULL"), nullable=True
    )
    initiator_id: Mapped[str] = mapped_column(String(64), nullable=False, default="system")
    company_id: Mapped[str] = mapped_column(String(64), nullable=False)
    draft_type: Mapped[str] = mapped_column(String(32), nullable=False, default="followup")
    content: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    source: Mapped[str] = mapped_column(String(32), nullable=False, default="agent_runtime")
    review_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        Index("ix_review_queue_scope_status", "org_id", "site_id", "status"),
        Index("ix_review_queue_run", "run_id"),
    )


__all__ = ["AgentRun", "AgentRunStep", "Base", "ReviewQueue", "utcnow"]
