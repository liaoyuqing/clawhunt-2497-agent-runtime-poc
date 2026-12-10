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
        model_name: str,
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
                    egress_attempts=0,
                    model_name=model_name,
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
        error_code: str | None = None,
    ) -> None:
        with self._session_factory() as session:
            session.add(
                AgentRunStep(
                    id=uuid.uuid4(),
                    run_id=run_id,
                    seq=seq,
                    tool_name=tool_name,
                    input_summary=input_summary,
                    output_summary=output_summary,
                    latency_ms=max(0, int(latency_ms)),
                    result=result,
                    error_code=error_code,
                )
            )
            session.commit()

    def finish_run(
        self,
        *,
        run_id: uuid.UUID,
        status: str,
        total_tokens: int,
        termination_reason: str | None,
        egress_attempts: int,
    ) -> None:
        with self._session_factory() as session:
            run = session.execute(select(AgentRun).where(AgentRun.run_id == run_id)).scalar_one()
            run.status = status
            run.finished_at = utcnow()
            run.total_tokens = int(total_tokens)
            run.termination_reason = termination_reason
            run.egress_attempts = int(egress_attempts)
            session.commit()

    def get_run(self, run_id: uuid.UUID) -> dict[str, Any] | None:
        with self._session_factory() as session:
            run = session.execute(select(AgentRun).where(AgentRun.run_id == run_id)).scalar_one_or_none()
            if run is None:
                return None
            return {
                "run_id": str(run.run_id),
                "agent_id": run.agent_id,
                "initiator_id": run.initiator_id,
                "org_id": str(run.org_id),
                "site_id": str(run.site_id),
                "status": run.status,
                "started_at": _as_iso(run.started_at),
                "finished_at": _as_iso(run.finished_at),
                "total_tokens": run.total_tokens,
                "termination_reason": run.termination_reason,
                "egress_attempts": run.egress_attempts,
                "model_name": run.model_name,
            }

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
                    "seq": row.seq,
                    "tool_name": row.tool_name,
                    "input_summary": row.input_summary,
                    "output_summary": row.output_summary,
                    "latency_ms": row.latency_ms,
                    "result": row.result,
                    "error_code": row.error_code,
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
