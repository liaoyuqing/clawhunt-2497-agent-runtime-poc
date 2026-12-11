"""AC2/AC4：终止原因落在 agent_run_step 的 result 与 output_summary 里。

需求把审计表结构写死：agent_run 只有 run_id/agent_id/initiator_id/org_id/site_id/
status/started_at/finished_at/total_tokens 这 9 个语义列，不另开 termination_reason
列；终止原因记录在「seq = 工具步数 + 1」的 runtime.terminate 步上。
"""
from __future__ import annotations

from agent_runtime.clock import FakeClock
from agent_runtime.harness import Harness
from agent_runtime.runtime import RunConfig
from tests.scenarios import DRAFTER, final, tool


def _run_and_steps(harness: Harness, *, max_steps: int, timeout_seconds: float, advance: float):
    script = (
        tool("search_companies", {"query": "智造"}, advance_seconds=advance),
        tool("list_events", {}),
        tool("search_kb", {"q": "SOP"}),
        final("不应到达。"),
    )
    result = harness.run(
        principal=DRAFTER,
        script=script,
        config=RunConfig(max_steps=max_steps, timeout_seconds=timeout_seconds),
        clock=FakeClock(),
    )
    assert result.status == "terminated"
    return result, harness.audit.list_steps(result.run_id)


def test_max_steps_reason_is_recorded_on_the_terminate_step(harness: Harness) -> None:
    result, steps = _run_and_steps(harness, max_steps=2, timeout_seconds=10, advance=0)

    run = harness.audit.get_run(result.run_id)
    assert run is not None
    assert run["status"] == "terminated"
    assert run["finished_at"] is not None
    assert "termination_reason" not in run  # agent_run 严格按需求 9 列，不加列

    terminate = steps[-1]
    assert terminate["tool_name"] == "runtime.terminate"
    assert terminate["result"] == "terminated"
    assert "max_steps_exceeded" in terminate["output_summary"]
    assert terminate["seq"] == len(steps)
    assert [step["seq"] for step in steps] == list(range(1, len(steps) + 1))


def test_wall_clock_timeout_reason_is_recorded_on_the_terminate_step(harness: Harness) -> None:
    result, steps = _run_and_steps(harness, max_steps=4, timeout_seconds=2.0, advance=3.0)

    run = harness.audit.get_run(result.run_id)
    assert run is not None
    assert run["status"] == "terminated"
    assert "termination_reason" not in run

    terminate = steps[-1]
    assert terminate["tool_name"] == "runtime.terminate"
    assert terminate["result"] == "terminated"
    assert "wall_clock_timeout" in terminate["output_summary"]
    assert [step["seq"] for step in steps] == list(range(1, len(steps) + 1))
