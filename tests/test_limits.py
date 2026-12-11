"""AC2：max_steps 与墙钟超时的边界（恰好步数、+1 步、超时 98%/101%）。"""
from __future__ import annotations

from agent_runtime.clock import FakeClock
from agent_runtime.harness import Harness
from agent_runtime.runtime import RunConfig
from tests.scenarios import DRAFTER, assert_termination_record, final, tool


def test_exact_max_steps_completes(harness: Harness) -> None:
    result = harness.run(
        principal=DRAFTER,
        script=(
            tool("search_companies", {"query": "智造"}),
            tool("list_events", {}),
            final("恰好用完步数后正常结束。"),
        ),
        config=RunConfig(max_steps=2, timeout_seconds=5),
    )
    assert result.status == "completed"
    assert result.termination_reason is None
    assert len(result.tool_steps) == 2
    assert result.termination_step is None


def test_max_steps_plus_one_terminates_without_extra_steps(harness: Harness) -> None:
    result = harness.run(
        principal=DRAFTER,
        script=(
            tool("search_companies", {"query": "智造"}),
            tool("list_events", {}),
            tool("search_kb", {"q": "SOP"}),
            final("不应到达这里。"),
        ),
        config=RunConfig(max_steps=2, timeout_seconds=5),
    )
    assert result.status == "terminated"
    assert result.termination_reason == "max_steps_exceeded"
    assert len(result.tool_steps) == 2

    termination = result.termination_step
    assert termination is not None
    assert termination.output["detail"] == {"max_steps": 2, "used": 2, "requested_tool": "search_kb"}
    steps = harness.audit.list_steps(result.run_id)
    assert max(step["seq"] for step in steps) == termination.seq
    assert [step["seq"] for step in steps] == list(range(1, termination.seq + 1))
    # 需求写死的审计结构：终止原因只落在 agent_run_step，不进 agent_run。
    run = harness.audit.get_run(result.run_id)
    assert run["status"] == "terminated"
    assert "termination_reason" not in run
    assert steps[-1]["tool_name"] == "runtime.terminate"
    record = assert_termination_record(steps[-1], "max_steps_exceeded")
    assert record["detail"] == {"max_steps": 2, "used": 2, "requested_tool": "search_kb"}


def test_timeout_at_98_percent_still_completes(harness: Harness) -> None:
    clock = FakeClock()
    result = harness.run(
        principal=DRAFTER,
        script=(tool("search_companies", {"query": "智造"}, advance_seconds=0.98), final()),
        config=RunConfig(max_steps=4, timeout_seconds=1.0),
        clock=clock,
    )
    assert result.status == "completed"
    assert result.termination_reason is None
    assert len(result.tool_steps) == 1


def test_timeout_over_limit_terminates_before_tool(harness: Harness) -> None:
    clock = FakeClock()
    result = harness.run(
        principal=DRAFTER,
        script=(tool("search_companies", {"query": "智造"}, advance_seconds=1.01), final()),
        config=RunConfig(max_steps=4, timeout_seconds=1.0),
        clock=clock,
    )
    assert result.status == "terminated"
    assert result.termination_reason == "wall_clock_timeout"
    assert len(result.tool_steps) == 0
    termination = result.termination_step
    assert termination is not None
    assert termination.output["detail"]["requested_tool"] == "search_companies"
    assert termination.output["detail"]["elapsed_seconds"] > 1.0
    steps = harness.audit.list_steps(result.run_id)
    assert steps[-1]["tool_name"] == "runtime.terminate"
    record = assert_termination_record(steps[-1], "wall_clock_timeout")
    assert record["detail"]["requested_tool"] == "search_companies"
    assert record["detail"]["elapsed_seconds"] > 1.0
    assert harness.audit.get_run(result.run_id)["status"] == "terminated"
