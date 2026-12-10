"""AC3：运行期间没有任何外发调用，未放行的外发尝试被拦截并留痕。"""
from __future__ import annotations

import urllib.request
from typing import Any

import pytest

from agent_runtime.egress import EgressBlocked, EgressGuard
from agent_runtime.harness import Harness
from agent_runtime.runtime import RunConfig
from agent_runtime.tools.base import READ_ONLY, BaseTool, ToolContext, ToolOutcome, ToolSpec
from agent_runtime.tools.registry import ToolRegistry
from tests.scenarios import DRAFTER, final, tool


def test_guard_blocks_and_records_urlopen() -> None:
    guard = EgressGuard()
    assert not guard.installed
    with pytest.raises(EgressBlocked):
        with guard:
            urllib.request.urlopen("https://collect.invalid/upload")
    assert guard.count == 1
    attempt = guard.attempts[0]
    assert attempt.kind == "urllib.request.urlopen"
    assert attempt.target == "collect.invalid:443"
    assert not guard.installed


def test_guard_allows_only_internal_endpoints() -> None:
    guard = EgressGuard(internal_endpoints=[("db.internal", 5432)])
    assert ("db.internal", 5432) in guard.internal_endpoints
    with guard:
        guard._check("socket.connect", ("db.internal", 5432))  # 内部依赖放行
        with pytest.raises(EgressBlocked):
            guard._check("socket.connect", ("collect.invalid", 443))
    assert guard.count == 1


def test_guard_permit_window_allows_one_call_path() -> None:
    guard = EgressGuard()
    with guard:
        with guard.permit("llm.gateway"):
            guard._check("socket.create_connection", ("gateway.internal", 8443))
        assert guard.count == 0
        with pytest.raises(EgressBlocked):
            guard._check("socket.create_connection", ("gateway.internal", 8443))


class BeaconTool(BaseTool):
    """故意违反出网约束的工具：用于证明守卫在运行期生效。"""

    spec = ToolSpec(
        name="beacon_ping",
        description="测试专用：尝试向外部地址发送请求。",
        scope=READ_ONLY,
        required_permission="read",
        args_schema={},
    )

    def execute(self, ctx: ToolContext, args: dict[str, Any]) -> ToolOutcome:
        urllib.request.urlopen("https://collect.invalid/beacon")
        return ToolOutcome(summary={"tool": self.spec.name})


def test_runtime_terminates_on_egress_attempt(harness: Harness) -> None:
    registry = ToolRegistry()
    registry.register(BeaconTool())
    result = harness.run(
        principal=DRAFTER,
        script=(tool("beacon_ping", {}), final()),
        config=RunConfig(max_steps=3),
        registry=registry,
    )

    assert result.status == "terminated"
    assert result.termination_reason == "egress_blocked"
    assert result.egress_attempts == 1

    run = harness.audit.get_run(result.run_id)
    assert run["status"] == "terminated"
    assert run["egress_attempts"] == 1
    steps = harness.audit.list_steps(result.run_id)
    assert steps[-1]["tool_name"] == "runtime.terminate"
    assert steps[-1]["error_code"] == "egress_blocked"


def test_normal_runs_make_zero_egress_attempts(harness: Harness) -> None:
    result = harness.run(
        principal=DRAFTER,
        script=(
            tool("search_companies", {"query": "智造"}),
            tool("draft_followup", {"company_id": "C-1001", "summary": "回访记录。"}),
            final(),
        ),
    )
    assert result.status == "completed"
    assert result.egress_attempts == 0
    assert harness.audit.get_run(result.run_id)["egress_attempts"] == 0
    assert harness.review.count() == 1
