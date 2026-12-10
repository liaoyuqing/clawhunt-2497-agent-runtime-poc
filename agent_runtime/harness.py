"""测试与演示共用支架：清表、装配运行器、读数。"""
from __future__ import annotations

import os
from typing import Any, Mapping, Sequence

from sqlalchemy import delete
from sqlalchemy.orm import Session, sessionmaker

from .audit import AuditStore, ReviewQueueStore
from .clock import Clock, RealClock
from .db import egress_guard_for
from .fixtures import StubBackend
from .iam import Principal
from .llm.mock import MockLLM
from .models import AgentRun, AgentRunStep, ReviewQueue
from .runtime import AgentRuntime, RunConfig, RunResult
from .tools.registry import ToolRegistry, default_registry


def reset_tables(session_factory: sessionmaker[Session]) -> None:
    with session_factory() as session:
        session.execute(delete(ReviewQueue))
        session.execute(delete(AgentRunStep))
        session.execute(delete(AgentRun))
        session.commit()


class Harness:
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        backend: StubBackend | None = None,
        database_url: str | None = None,
    ) -> None:
        self.session_factory = session_factory
        self.audit = AuditStore(session_factory)
        self.review = ReviewQueueStore(session_factory)
        self.backend = backend or StubBackend()
        self.database_url = database_url or (os.environ.get("DATABASE_URL") or "")

    def reset(self) -> None:
        reset_tables(self.session_factory)

    def runtime(
        self,
        *,
        principal: Principal,
        script: Sequence[Mapping[str, Any]],
        config: RunConfig | None = None,
        clock: Clock | None = None,
        backend: StubBackend | None = None,
        registry: ToolRegistry | None = None,
        egress: Any | None = None,
        model_name: str | None = None,
        allow_model_egress: bool = False,
    ) -> AgentRuntime:
        active_clock = clock or RealClock()
        guard = egress if egress is not None else egress_guard_for(self.database_url)
        return AgentRuntime(
            llm=MockLLM(script, clock=active_clock),
            registry=registry or default_registry(),
            audit=self.audit,
            review_queue=self.review,
            backend=backend or self.backend,
            config=config or RunConfig(),
            clock=active_clock,
            egress=guard,
            model_name=model_name,
            allow_model_egress=allow_model_egress,
        )

    def run(
        self,
        *,
        principal: Principal,
        script: Sequence[Mapping[str, Any]],
        task: str = "场景任务",
        config: RunConfig | None = None,
        clock: Clock | None = None,
        backend: StubBackend | None = None,
        registry: ToolRegistry | None = None,
        egress: Any | None = None,
    ) -> RunResult:
        runtime = self.runtime(
            principal=principal,
            script=script,
            config=config,
            clock=clock,
            backend=backend,
            registry=registry,
            egress=egress,
        )
        return runtime.run(principal=principal, task=task)


__all__ = ["Harness", "reset_tables"]
