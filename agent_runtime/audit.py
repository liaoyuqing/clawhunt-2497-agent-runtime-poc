"""审计与复核队列写入。

AuditStore 只写 agent_run / agent_run_step；ReviewQueueStore 只写 review_queue。
两者都是"写一行、提交一次"，运行中途崩溃也能查到已发生的步骤。
"""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from .models import AgentRun, AgentRunStep, ReviewQueue, utcnow
from .termination import parse_record


def _as_iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


class AuditStore:
    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._session_factory = session_factory

    def start_run(
        self,
        *,
        run_id: uuid.UUID,
        agent_id: str,
        initiator_id: str,
        org_id: uuid.UUID,
        site_id: uuid.UUID,
        started_at: datetime | None = None,
    ) -> None:
        started = started_at or utcnow()
        with self._session_factory() as session:
            session.add(
                AgentRun(
                    id=uuid.uuid4(),
                    run_id=run_id,
                    agent_id=agent_id,
                    initiator_id=initiator_id,
                    org_id=org_id,
                    site_id=site_id,
                    status="running",
                    started_at=started,
                    total_tokens=0,
                    created_at=started,
                    created_by=initiator_id,
                )
            )
            session.commit()

    def record_step(
        self,
        *,
        run_id: uuid.UUID,
        seq: int,
        tool_name: str,
        input_summary: str,
        output_summary: str,
        latency_ms: int,
        result: str,
    ) -> None:
        # 终止/拒绝步的 output_summary 必须是合法结构化 JSON：越界就地抛错，
        # 不让脏记录进库（AC2 要求终止原因可机器断言）。
        if result in ("terminated", "denied"):
            parse_record(output_summary)
        with self._session_factory() as session:
            # 平台通用列沿用所属 run：org_id/site_id 原样带下，发起人取 initiator_id（与 run.created_by 同值）。
            run = session.execute(select(AgentRun).where(AgentRun.run_id == run_id)).scalar_one()
            session.add(
                AgentRunStep(
                    id=uuid.uuid4(),
                    run_id=run_id,
                    org_id=run.org_id,
                    site_id=run.site_id,
                    seq=seq,
                    tool_name=tool_name,
                    input_summary=input_summary,
                    output_summary=output_summary,
                    latency_ms=max(0, int(latency_ms)),
                    result=result,
                    created_by=run.initiator_id,
                )
            )
            session.commit()

    def finish_run(
        self,
        *,
        run_id: uuid.UUID,
        status: str,
        total_tokens: int,
    ) -> None:
        with self._session_factory() as session:
            run = session.execute(select(AgentRun).where(AgentRun.run_id == run_id)).scalar_one()
            run.status = status
            run.finished_at = utcnow()
            run.total_tokens = int(total_tokens)
            session.commit()

    def get_run(self, run_id: uuid.UUID) -> dict[str, Any] | None:
        with self._session_factory() as session:
            run = session.execute(select(AgentRun).where(AgentRun.run_id == run_id)).scalar_one_or_none()
            if run is None:
                return None
            return {
                "id": str(run.id),
                "run_id": str(run.run_id),
                "agent_id": run.agent_id,
                "initiator_id": run.initiator_id,
                "org_id": str(run.org_id),
                "site_id": str(run.site_id),
                "status": run.status,
                "started_at": _as_iso(run.started_at),
                "finished_at": _as_iso(run.finished_at),
                "total_tokens": run.total_tokens,
                "created_at": _as_iso(run.created_at),
                "created_by": run.created_by,
                "updated_at": _as_iso(run.updated_at),
                "deleted_at": _as_iso(run.deleted_at),
            }

    def get_termination_reason(self, run_id: uuid.UUID) -> str | None:
        """结构化读入口：本 run 的终止原因（AC2）。

        不是 agent_run 的列，而是从 agent_run_step 的终止步解析：
        tool_name=runtime.terminate、result=terminated，output_summary 是固定四键 JSON，
        error_code 即原因。没有终止步时返回 None。
        """
        with self._session_factory() as session:
            run = session.execute(
                select(AgentRun).where(AgentRun.run_id == run_id)
            ).scalar_one_or_none()
            if run is None:
                return None
            return run.termination_reason

    def list_steps(self, run_id: uuid.UUID) -> list[dict[str, Any]]:
        with self._session_factory() as session:
            rows = (
                session.execute(
                    select(AgentRunStep).where(AgentRunStep.run_id == run_id).order_by(AgentRunStep.seq)
                )
                .scalars()
                .all()
            )
            return [
                {
                    "id": str(row.id),
                    "run_id": str(row.run_id),
                    "org_id": str(row.org_id),
                    "site_id": str(row.site_id),
                    "seq": row.seq,
                    "tool_name": row.tool_name,
                    "input_summary": row.input_summary,
                    "output_summary": row.output_summary,
                    "latency_ms": row.latency_ms,
                    "result": row.result,
                    "created_at": _as_iso(row.created_at),
                    "created_by": row.created_by,
                    "updated_at": _as_iso(row.updated_at),
                    "deleted_at": _as_iso(row.deleted_at),
                }
                for row in rows
            ]

    def count_runs(self) -> int:
        with self._session_factory() as session:
            return int(session.execute(select(func.count()).select_from(AgentRun)).scalar_one())


class ReviewQueueStore:
    """草稿入队：只写 review_queue，不发送、不写任何外发记录。"""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._session_factory = session_factory

    def enqueue(
        self,
        *,
        org_id: uuid.UUID,
        site_id: uuid.UUID,
        run_id: uuid.UUID | None,
        initiator_id: str,
        company_id: str,
        draft_type: str,
        content: str,
        created_by: str,
        source: str = "agent_runtime",
        review_note: str | None = None,
    ) -> uuid.UUID:
        row_id = uuid.uuid4()
        with self._session_factory() as session:
            session.add(
                ReviewQueue(
                    id=row_id,
                    org_id=org_id,
                    site_id=site_id,
                    run_id=run_id,
                    initiator_id=initiator_id,
                    company_id=company_id,
                    draft_type=draft_type,
                    content=content,
                    status="pending",
                    source=source,
                    created_by=created_by,
                    review_note=review_note,
                )
            )
            session.commit()
        return row_id

    def list_rows(self, *, org_id: uuid.UUID | None = None) -> list[dict[str, Any]]:
        with self._session_factory() as session:
            stmt = select(ReviewQueue).order_by(ReviewQueue.created_at)
            if org_id is not None:
                stmt = stmt.where(ReviewQueue.org_id == org_id)
            rows = session.execute(stmt).scalars().all()
            return [
                {
                    "id": str(row.id),
                    "org_id": str(row.org_id),
                    "site_id": str(row.site_id),
                    "run_id": str(row.run_id) if row.run_id else None,
                    "initiator_id": row.initiator_id,
                    "company_id": row.company_id,
                    "draft_type": row.draft_type,
                    "content": row.content,
                    "status": row.status,
                    "source": row.source,
                    "created_by": row.created_by,
                    "review_note": row.review_note,
                }
                for row in rows
            ]

    def count(self) -> int:
        with self._session_factory() as session:
            return int(session.execute(select(func.count()).select_from(ReviewQueue)).scalar_one())


__all__ = ["AuditStore", "ReviewQueueStore"]
