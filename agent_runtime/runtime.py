"""Agent 运行循环。

职责：
1. 逐步向 LLM 要决策，只执行注册表内的工具，并校验调用主体的权限；
2. 超出 max_steps 或墙钟超时立即终止，并把终止原因写进 agent_run_step；
3. 每步写一条 agent_run_step，运行起止写 agent_run；
4. 全程挂出网守卫：任何未被显式放行的外发尝试都会被拦截并计数。
"""
from __future__ import annotations

import uuid
from contextlib import nullcontext
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Mapping

from .audit import AuditStore, ReviewQueueStore
from .clock import Clock, RealClock
from .egress import EgressBlocked, EgressGuard
from .errors import AgentRuntimeError, ToolError
from .fixtures import StubBackend
from .iam import Principal
from .llm.base import Decision, LLMClient, build_prompt
from .summary import compact
from .termination import (
    TERMINATE_TOOL_NAME,
    StepRecord,
    parse_record,
)
from .tools.base import ToolContext
from .tools.registry import ToolRegistry

FINAL_STEP = "llm.final"
TERMINATE_STEP = TERMINATE_TOOL_NAME
FAIL_STEP = "runtime.fail"
RUNTIME_STEPS = frozenset({FINAL_STEP, TERMINATE_STEP, FAIL_STEP})


@dataclass(frozen=True)
class RunConfig:
    max_steps: int = 6
    timeout_seconds: float = 30.0

    def __post_init__(self) -> None:
        if self.max_steps < 1:
            raise ValueError("max_steps 必须 >= 1")
        if self.timeout_seconds <= 0:
            raise ValueError("timeout_seconds 必须 > 0")


@dataclass
class StepView:
    seq: int
    tool_name: str
    result: str
    error_code: str | None
    latency_ms: int
    input: Mapping[str, Any]
    output: Mapping[str, Any]


@dataclass
class RunResult:
    run_id: uuid.UUID
    status: str
    termination_reason: str | None
    steps: list[StepView]
    total_tokens: int
    egress_attempts: int
    answer: str
    principal: Principal
    model_name: str

    @property
    def tool_steps(self) -> list[StepView]:
        return [step for step in self.steps if step.tool_name not in RUNTIME_STEPS]

    @property
    def denied_steps(self) -> list[StepView]:
        return [step for step in self.steps if step.result == "denied"]

    @property
    def executed_tools(self) -> list[str]:
        return [step.tool_name for step in self.tool_steps if step.result == "ok"]

    @property
    def final_step(self) -> StepView | None:
        return next((step for step in self.steps if step.tool_name == FINAL_STEP), None)

    @property
    def termination_step(self) -> StepView | None:
        return next((step for step in self.steps if step.tool_name == TERMINATE_STEP), None)


class AgentRuntime:
    def __init__(
        self,
        *,
        llm: LLMClient,
        registry: ToolRegistry,
        audit: AuditStore,
        review_queue: ReviewQueueStore,
        backend: StubBackend,
        config: RunConfig | None = None,
        clock: Clock | None = None,
        egress: EgressGuard | None = None,
        model_name: str | None = None,
        allow_model_egress: bool = False,
    ) -> None:
        self._llm = llm
        self._registry = registry
        self._audit = audit
        self._review_queue = review_queue
        self._backend = backend
        self._config = config or RunConfig()
        self._clock = clock or RealClock()
        self._egress = egress or EgressGuard()
        self._model_name = model_name or getattr(llm, "name", "unknown")
        self._allow_model_egress = allow_model_egress

    @property
    def model_name(self) -> str:
        return self._model_name

    def run(self, *, principal: Principal, task: str) -> RunResult:
        run_id = uuid.uuid4()
        started = self._clock.now()
        started_at = datetime.now(timezone.utc)
        steps: list[StepView] = []
        total_tokens = 0
        status = "completed"
        reason: str | None = None
        answer = ""

        owns_guard = not self._egress_installed
        if owns_guard:
            self._egress.install()

        self._audit.start_run(
            run_id=run_id,
            agent_id=principal.agent_id,
            initiator_id=principal.initiator_id,
            org_id=principal.org_id,
            site_id=principal.site_id,
            started_at=started_at,
        )

        try:
            while True:
                if self._clock.now() - started > self._config.timeout_seconds:
                    status, reason = "terminated", "wall_clock_timeout"
                    self._record_termination(
                        run_id, steps, reason, {"elapsed_seconds": round(self._clock.now() - started, 3)}
                    )
                    break

                decision = self._ask(principal, task, steps)
                total_tokens += decision.total_tokens

                if decision.kind == "final":
                    answer = decision.content
                    self._append(
                        run_id,
                        steps,
                        tool_name=FINAL_STEP,
                        result="ok",
                        input_value={"kind": "final"},
                        output_value={"answer": answer[:400], "total_tokens": total_tokens},
                    )
                    break

                if decision.kind != "tool":
                    status, reason = "failed", "invalid_decision"
                    self._append(
                        run_id,
                        steps,
                        tool_name=FAIL_STEP,
                        result="error",
                        input_value={"kind": decision.kind},
                        output_value={"reason": "invalid_decision", "error_code": "invalid_decision"},
                    )
                    break

                if self._clock.now() - started > self._config.timeout_seconds:
                    status, reason = "terminated", "wall_clock_timeout"
                    self._record_termination(
                        run_id,
                        steps,
                        reason,
                        {
                            "elapsed_seconds": round(self._clock.now() - started, 3),
                            "requested_tool": decision.tool,
                        },
                    )
                    break

                used = sum(1 for step in steps if step.tool_name not in RUNTIME_STEPS)
                if used >= self._config.max_steps:
                    status, reason = "terminated", "max_steps_exceeded"
                    self._record_termination(
                        run_id,
                        steps,
                        reason,
                        {"max_steps": self._config.max_steps, "used": used, "requested_tool": decision.tool},
                    )
                    break

                self._execute_tool(run_id, steps, principal, decision)
        except EgressBlocked as exc:
            status, reason = "terminated", "egress_blocked"
            self._record_termination(run_id, steps, reason, {"detail": str(exc)})
        except Exception as exc:  # 未预期异常也要留痕
            status, reason = "failed", "internal_error"
            self._append(
                run_id,
                steps,
                tool_name=FAIL_STEP,
                result="error",
                input_value={"phase": "runtime"},
                output_value={"error_code": "internal_error", "detail": str(exc)[:300]},
            )
        finally:
            # 先取计数、再写审计，最后才卸守卫：最后一次审计写也在守卫覆盖内
            egress_attempts = self._egress.count
            self._audit.finish_run(
                run_id=run_id,
                status=status,
                total_tokens=total_tokens,
            )
            if owns_guard:
                self._egress.uninstall()

        return RunResult(
            run_id=run_id,
            status=status,
            termination_reason=reason,
            steps=steps,
            total_tokens=total_tokens,
            egress_attempts=egress_attempts,
            answer=answer,
            principal=principal,
            model_name=self._model_name,
        )

    @property
    def _egress_installed(self) -> bool:
        return bool(getattr(self._egress, "_installed", False))

    def _ask(self, principal: Principal, task: str, steps: list[StepView]) -> Decision:
        history = [
            {"tool_name": step.tool_name, "result": step.result, "error_code": step.error_code}
            for step in steps
        ]
        prompt = build_prompt(
            task=task, principal=principal, tools=self._registry.specs(), history=history
        )
        permit = self._egress.permit("llm.gateway") if self._allow_model_egress else nullcontext()
        with permit:
            return self._llm.decide(prompt=prompt, tools=self._registry.specs(), history=history)

    def _execute_tool(
        self,
        run_id: uuid.UUID,
        steps: list[StepView],
        principal: Principal,
        decision: Decision,
    ) -> None:
        if self._run_ended(steps):
            record = StepRecord(
                status="denied",
                error_code="run_terminated",
                reason="run_terminated",
                detail={"message": "运行已进入终态，拒绝执行任何工具（含草稿入队）"},
            )
            self._append(
                run_id,
                steps,
                tool_name=decision.tool,
                result="denied",
                input_value={"arguments": decision.arguments},
                output_value={
                    **record.as_dict(),
                    "decision": "rejected",
                    "message": "运行已进入终态，拒绝执行任何工具（含草稿入队）",
                },
                output_summary=record.to_json(),
            )
            return

        tool = self._registry.get(decision.tool)
        if tool is None:
            record = StepRecord(
                status="denied",
                error_code="unregistered_tool",
                reason="unregistered_tool",
                detail={"message": "工具未注册，调用被拒绝"},
            )
            self._append(
                run_id,
                steps,
                tool_name=decision.tool,
                result="denied",
                input_value={"arguments": decision.arguments},
                output_value={
                    **record.as_dict(),
                    "decision": "rejected",
                    "message": "工具未注册，调用被拒绝",
                },
                output_summary=record.to_json(),
            )
            return

        if not principal.allows(tool.spec.required_permission):
            record = StepRecord(
                status="denied",
                error_code="unauthorized_tool",
                reason="unauthorized_tool",
                detail={"required_permission": tool.spec.required_permission},
            )
            self._append(
                run_id,
                steps,
                tool_name=tool.spec.name,
                result="denied",
                input_value={"arguments": decision.arguments},
                output_value={
                    **record.as_dict(),
                    "decision": "rejected",
                    "required_permission": tool.spec.required_permission,
                },
                output_summary=record.to_json(),
            )
            return

        context = ToolContext(
            principal=principal,
            run_id=run_id,
            backend=self._backend,
            review_queue=self._review_queue,
            clock=self._clock,
        )
        started = self._clock.now()
        result = "ok"
        error_code: str | None = None
        try:
            outcome = tool(context, decision.arguments)
            output: Mapping[str, Any] = dict(outcome.summary)
        except ToolError as exc:
            result, error_code = "error", exc.code
            output = {"error_code": exc.code, "message": exc.message, "retryable": exc.retryable}
        except EgressBlocked:
            raise
        except Exception as exc:  # 桩内部异常不得打穿运行循环
            result, error_code = "error", "tool_internal_error"
            output = {"error_code": "tool_internal_error", "message": str(exc)[:200]}
        latency_ms = int(max(0.0, self._clock.now() - started) * 1000)
        self._append(
            run_id,
            steps,
            tool_name=tool.spec.name,
            result=result,
            input_value={"arguments": decision.arguments},
            output_value=output,
            latency_ms=latency_ms,
        )

    def _record_termination(
        self,
        run_id: uuid.UUID,
        steps: list[StepView],
        reason: str,
        detail: Mapping[str, Any],
    ) -> None:
        """写终止步：result 固定 'terminated'，output_summary 是固定四键 JSON。

        output_summary 不走 summary.compact()（那会截断成非法 JSON）：
        StepRecord.to_json() 自己保证不超过 600 字符且始终是合法 JSON。
        """
        record = StepRecord(status="terminated", error_code=reason, reason=reason, detail=detail)
        payload = record.as_dict()
        self._append(
            run_id,
            steps,
            tool_name=TERMINATE_STEP,
            result="terminated",
            input_value={"reason": reason, "detail": detail},
            output_value=payload,
            output_summary=record.to_json(),
        )

    @staticmethod
    def _run_ended(steps: list[StepView]) -> bool:
        """运行是否已进入终态（终止步 / 最终答复步 / 失败步已落库）。

        循环在写下终态步之后立即 break，这里再在工具执行入口兜一层：
        即便绕过循环（重放步骤、外部恢复执行、脚本化 LLM 连续给决策），
        终态之后也不会再执行任何工具，draft_followup 不会写 review_queue。
        """
        return any(
            step.tool_name in RUNTIME_STEPS or step.result == "terminated"
            for step in steps
        )

    def _append(
        self,
        run_id: uuid.UUID,
        steps: list[StepView],
        *,
        tool_name: str,
        result: str,
        input_value: Mapping[str, Any],
        output_value: Mapping[str, Any],
        latency_ms: int = 0,
        output_summary: str | None = None,
    ) -> StepView:
        seq = len(steps) + 1
        raw_code = output_value.get("error_code")
        error_code = str(raw_code) if raw_code is not None else None
        step = StepView(
            seq=seq,
            tool_name=tool_name,
            result=result,
            error_code=error_code,
            latency_ms=max(0, int(latency_ms)),
            input=input_value,
            output=output_value,
        )
        steps.append(step)
        self._audit.record_step(
            run_id=run_id,
            seq=seq,
            tool_name=tool_name,
            input_summary=compact(input_value),
            output_summary=output_summary if output_summary is not None else compact(output_value),
            latency_ms=step.latency_ms,
            result=result,
        )
        return step


__all__ = [
    "AgentRuntime",
    "FINAL_STEP",
    "FAIL_STEP",
    "RUNTIME_STEPS",
    "RunConfig",
    "RunResult",
    "StepView",
    "TERMINATE_STEP",
]
