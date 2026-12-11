"""AC2/AC4：终止原因既写进 agent_run_step，也写进 agent_run.termination_reason。"""
from __future__ import annotations

from agent_runtime.clock import FakeClock
from agent_runtime.harness import Harness
from agent_runtime.runtime import RunConfig
from tests.scenarios import DRAFTER, final, tool


def test_max_steps_writes_reason_into_agent_run(harness: Harness) -> None:
    result = harness.run(
        principal=DRAFTER,
        script=(
            tool("search_companies", {"query": "智造"}),
            tool("list_events", {}),
            tool("search_kb", {"q": "SOP"}),
        ),
        config=RunConfig(max_steps=2, timeout_seconds=10),
    )

    assert result.status == "terminated"
    run = harness.audit.get_run(result.run_id)
    assert run is not None
    assert run["status"] == "terminated"
    assert run["termination_reason"] == "max_steps_exceeded"
    assert run["finished_at"] is not None
    steps = harness.audit.list_steps(result.run_id)
    assert steps[-1]["tool_name"] == "runtime.terminate"
    assert steps[-1]["error_code"] == "max_steps_exceeded"


def test_wall_clock_timeout_writes_reason_into_agent_run(harness: Harness) -> None:
    result = harness.run(
        principal=DRAFTER,
        script=(tool("search_companies", {"query": "智造"}, advance_seconds=3.0),),
        config=RunConfig(max_steps=4, timeout_seconds=2.0),
        clock=FakeClock(),
    )

    assert result.status == "terminated"
    run = harness.audit.get_run(result.run_id)
    assert run is not None
    assert run["status"] == "terminated"
    assert run["termination_reason"] == "wall_clock_timeout"
    assert run["finished_at"] is not None
    steps = harness.audit.list_steps(result.run_id)
    assert steps[-1]["tool_name"] == "runtime.terminate"
    assert steps[-1]["error_code"] == "wall_clock_timeout"
