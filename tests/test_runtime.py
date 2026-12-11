"""运行循环集成：步数闸、草稿边界、审计完整性与两次运行互不串号。"""
from __future__ import annotations

from agent_runtime.harness import Harness
from agent_runtime.runtime import RunConfig
from tests.scenarios import DRAFTER, assert_termination_record, final, tool


def test_max_steps_terminates_and_keeps_sequence(harness: Harness) -> None:
    result = harness.run(
        principal=DRAFTER,
        script=(
            tool("search_companies", {"query": "智造"}),
            tool("list_events", {}),
            tool("search_kb", {"q": "SOP"}),
        ),
        config=RunConfig(max_steps=2, timeout_seconds=5),
    )
    assert result.status == "terminated"
    steps = harness.audit.list_steps(result.run_id)
    assert steps[-1]["seq"] == len(steps)
    record = assert_termination_record(steps[-1], "max_steps_exceeded")
    assert record["reason"] == "max_steps_exceeded"


def test_draft_run_has_no_outbound_and_single_queue_row(harness: Harness) -> None:
    result = harness.run(
        principal=DRAFTER,
        script=(tool("draft_followup", {"company_id": "C-1001", "summary": "回访记录。"}), final()),
    )
    assert result.egress_attempts == 0
    assert harness.review.count() == 1
    assert result.tool_steps[0].output["outbound_calls"] == 0


def test_zero_tool_run_still_has_agent_run_row(harness: Harness) -> None:
    result = harness.run(principal=DRAFTER, script=(final("没有可执行动作。"),))
    run = harness.audit.get_run(result.run_id)
    assert run["status"] == "completed"
    assert len(harness.audit.list_steps(result.run_id)) == 1
    assert harness.audit.list_steps(result.run_id)[0]["tool_name"] == "llm.final"


def test_tokens_match_mock_usage(harness: Harness) -> None:
    result = harness.run(
        principal=DRAFTER,
        script=(
            tool("search_companies", {"query": "智造"}),
            tool("list_events", {}),
            final(),
        ),
    )
    expected = (11 + 5) * 3
    assert result.total_tokens == expected
    assert harness.audit.get_run(result.run_id)["total_tokens"] == expected


def test_two_runs_do_not_share_steps(harness: Harness) -> None:
    first = harness.run(
        principal=DRAFTER,
        script=(tool("search_companies", {"query": "智造"}), final()),
    )
    second = harness.run(
        principal=DRAFTER,
        script=(tool("list_events", {}), tool("search_kb", {"q": "SOP"}), final()),
    )

    assert first.run_id != second.run_id
    assert len(harness.audit.list_steps(first.run_id)) == 2
    assert len(harness.audit.list_steps(second.run_id)) == 3
    assert harness.audit.count_runs() == 2
