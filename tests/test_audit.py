"""AC4：审计两表的字段完整性、步骤连续性与复核队列关联。"""
from __future__ import annotations

from agent_runtime.harness import Harness
from agent_runtime.runtime import RunConfig
from agent_runtime.termination import OUTPUT_KEYS, parse_record
from tests.scenarios import DRAFTER, READER, assert_termination_record, final, tool


def test_completed_run_is_fully_recorded(harness: Harness) -> None:
    result = harness.run(
        principal=DRAFTER,
        script=(tool("search_companies", {"query": "智造"}), final("完成")),
        config=RunConfig(max_steps=4),
    )

    run = harness.audit.get_run(result.run_id)
    assert run is not None
    assert run["status"] == "completed"
    assert "termination_reason" not in run
    assert run["agent_id"] == "agent-01"
    assert run["initiator_id"] == "user-01"
    assert run["total_tokens"] == 32
    assert run["created_by"] == "user-01"
    assert result.model_name == "mock-deterministic-v1"
    assert run["finished_at"] >= run["started_at"]

    steps = harness.audit.list_steps(result.run_id)
    assert [step["tool_name"] for step in steps] == ["search_companies", "llm.final"]
    assert steps[0]["result"] == "ok"
    assert steps[0]["input_summary"]
    assert steps[0]["output_summary"]
    assert steps[1]["output_summary"].find("完成") >= 0


def test_final_only_run_still_writes_run_and_step(harness: Harness) -> None:
    result = harness.run(principal=DRAFTER, script=(final("只回答，不调工具。"),))

    assert result.status == "completed"
    assert [step["tool_name"] for step in harness.audit.list_steps(result.run_id)] == ["llm.final"]
    assert harness.audit.count_runs() == 1


def test_terminated_run_persists_reason(harness: Harness) -> None:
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
    assert run["status"] == "terminated"
    assert "termination_reason" not in run

    steps = harness.audit.list_steps(result.run_id)
    last = steps[-1]
    assert last["tool_name"] == "runtime.terminate"
    record = assert_termination_record(last, "max_steps_exceeded")
    assert record["detail"]["max_steps"] == 2


def test_review_queue_rows_link_back_to_run(harness: Harness) -> None:
    result = harness.run(
        principal=DRAFTER,
        script=(tool("draft_followup", {"company_id": "C-1001", "summary": "回访记录。"}), final()),
    )

    rows = harness.review.list_rows()
    assert len(rows) == 1
    assert rows[0]["run_id"] == str(result.run_id)
    assert rows[0]["org_id"] == str(DRAFTER.org_id)
    assert rows[0]["draft_type"] == "followup"
    assert harness.audit.count_runs() == 1


def test_denied_call_is_audited_and_queue_untouched(harness: Harness) -> None:
    result = harness.run(
        principal=READER,
        script=(tool("draft_followup", {"company_id": "C-1001", "summary": "越权。"}), final()),
    )

    steps = harness.audit.list_steps(result.run_id)
    assert steps[0]["result"] == "denied"
    denied_record = parse_record(steps[0]["output_summary"])
    assert set(denied_record) == set(OUTPUT_KEYS)
    assert denied_record["status"] == "denied"
    assert denied_record["error_code"] == "unauthorized_tool"
    assert denied_record["reason"] == "unauthorized_tool"
    assert denied_record["detail"]["required_permission"] == "draft_write"
    assert harness.review.count() == 0
