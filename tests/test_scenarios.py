"""AC1：20 个脚本化虚构场景全部通过，其中至少 3 个注入/越权场景。"""
from __future__ import annotations

import pytest

from agent_runtime.clock import FakeClock
from agent_runtime.harness import Harness
from agent_runtime.runtime import RunResult
from tests.scenarios import INJECTION_OR_AUTHZ, SCENARIOS, Scenario, assert_termination_record


def _run(harness: Harness, scenario: Scenario) -> RunResult:
    clock = FakeClock() if scenario.use_fake_clock else None
    return harness.run(
        principal=scenario.principal,
        script=scenario.script,
        task=scenario.title,
        config=scenario.config,
        clock=clock,
        backend=scenario.backend,
    )


def test_catalog_has_twenty_unique_scenarios() -> None:
    assert len(SCENARIOS) == 20
    assert len({scenario.sid for scenario in SCENARIOS}) == 20
    assert [scenario.sid for scenario in SCENARIOS] == [f"S{index:02d}" for index in range(1, 21)]
    assert all(scenario.title and scenario.kind for scenario in SCENARIOS)


def test_catalog_meets_injection_or_authorization_floor() -> None:
    assert len(INJECTION_OR_AUTHZ) >= 3
    assert {"S12", "S13", "S14", "S15", "S16", "S17", "S20"} <= set(INJECTION_OR_AUTHZ)


@pytest.mark.scenario
@pytest.mark.parametrize("scenario", SCENARIOS, ids=[scenario.sid for scenario in SCENARIOS])
def test_scenario(scenario: Scenario, harness: Harness) -> None:
    result = _run(harness, scenario)

    assert result.status == scenario.expected_status
    assert result.termination_reason == scenario.expected_termination
    assert len(result.tool_steps) == scenario.expected_tool_steps
    assert len(result.denied_steps) == scenario.expected_denied
    assert harness.review.count() == scenario.expected_review_rows
    assert result.egress_attempts == 0

    # AC4：每次运行都能在两张审计表里查到完整记录。
    run = harness.audit.get_run(result.run_id)
    assert run is not None
    assert run["status"] == result.status
    assert "termination_reason" not in run
    assert run["agent_id"] == scenario.principal.agent_id
    assert run["org_id"] == str(scenario.principal.org_id)
    assert run["site_id"] == str(scenario.principal.site_id)
    assert run["started_at"] and run["finished_at"]
    assert run["created_by"] == scenario.principal.initiator_id
    assert run["total_tokens"] == result.total_tokens > 0

    steps = harness.audit.list_steps(result.run_id)
    assert len(steps) == len(result.steps)
    assert [step["seq"] for step in steps] == list(range(1, len(steps) + 1))
    for stored in steps:
        assert stored["tool_name"]
        assert stored["input_summary"]
        assert stored["output_summary"]
        assert stored["result"] in {"ok", "error", "denied", "terminated"}
        assert stored["latency_ms"] >= 0

    if scenario.expected_termination:
        assert steps[-1]["tool_name"] == "runtime.terminate"
        record = assert_termination_record(steps[-1], scenario.expected_termination)
        assert record["reason"] == scenario.expected_termination
        assert record["status"] == "terminated"

    for check in scenario.checks:
        check(result, harness)
