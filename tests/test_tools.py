"""工具参数边界与摘要截断规则。"""
from __future__ import annotations

from agent_runtime.harness import Harness
from agent_runtime.runtime import RunConfig
from agent_runtime.summary import DEFAULT_LIMIT, compact
from tests.scenarios import DRAFTER, final, tool


def test_limit_cap_is_fifty_and_reported(harness: Harness) -> None:
    result = harness.run(
        principal=DRAFTER,
        script=(tool("search_companies", {"limit": 500}), final()),
        config=RunConfig(max_steps=4),
    )
    output = result.tool_steps[0].output
    assert output["requested_limit"] == 500
    assert output["limit_applied"] == 50
    assert output["limit_capped"] is True
    assert output["count"] <= 50


def test_zero_limit_is_rejected(harness: Harness) -> None:
    result = harness.run(
        principal=DRAFTER,
        script=(tool("search_companies", {"limit": 0}), final()),
        config=RunConfig(max_steps=4),
    )
    step = result.tool_steps[0]
    assert step.result == "error"
    assert step.error_code == "invalid_argument"


def test_reversed_date_range_is_rejected(harness: Harness) -> None:
    result = harness.run(
        principal=DRAFTER,
        script=(tool("list_events", {"from": "2026-12-31", "to": "2026-01-01"}), final()),
        config=RunConfig(max_steps=4),
    )
    assert result.tool_steps[0].error_code == "invalid_argument"


def test_summary_is_truncated_to_limit() -> None:
    text = compact({"blob": "a" * 5000})
    assert len(text) <= DEFAULT_LIMIT
    assert text.endswith("(truncated)")
