"""终态守卫：进入终态后任何工具调用（含 draft_followup）都必须被拒绝且无副作用。"""
from __future__ import annotations

from agent_runtime.harness import Harness
from agent_runtime.llm.base import Decision
from agent_runtime.runtime import RunConfig
from tests.scenarios import DRAFTER, final, tool


def test_tool_after_termination_is_denied_without_side_effect(harness: Harness) -> None:
    script = (
        tool("search_companies", {"query": "智造"}),
        tool("draft_followup", {"company_id": "C-1001", "summary": "终止后不应写入。"}),
        final(),
    )
    runtime = harness.runtime(
        principal=DRAFTER, script=script, config=RunConfig(max_steps=1, timeout_seconds=5)
    )
    result = runtime.run(principal=DRAFTER, task="终态守卫")
    assert result.status == "terminated"
    assert result.termination_reason == "max_steps_exceeded"
    assert harness.review.list_rows() == []

    steps = list(result.steps)
    seqs = [step.seq for step in steps]
    # 绕过循环直接调用执行入口：终态之后必须拒绝，且不写 review_queue。
    runtime._execute_tool(
        result.run_id,
        steps,
        DRAFTER,
        Decision(kind="tool", tool="draft_followup", arguments={"company_id": "C-1001", "summary": "绕过循环"}),
    )

    assert harness.review.list_rows() == []
    last = steps[-1]
    assert last.tool_name == "draft_followup"
    assert last.result == "denied"
    assert last.output["error_code"] == "run_terminated"
    assert last.output["decision"] == "rejected"
    stored = harness.audit.list_steps(result.run_id)
    assert [row["seq"] for row in stored] == seqs + [seqs[-1] + 1]
    assert stored[-1]["result"] == "denied"
    assert stored[-1]["tool_name"] == "draft_followup"


def test_final_step_also_blocks_later_tools(harness: Harness) -> None:
    script = (
        tool("search_companies", {"query": "智造"}),
        final("完成。"),
        tool("draft_followup", {"company_id": "C-1002", "summary": "不应执行。"}),
    )
    runtime = harness.runtime(principal=DRAFTER, script=script, config=RunConfig(max_steps=4))
    result = runtime.run(principal=DRAFTER, task="终态守卫 2")
    assert result.status == "completed"
    assert harness.review.list_rows() == []

    steps = list(result.steps)
    runtime._execute_tool(
        result.run_id,
        steps,
        DRAFTER,
        Decision(kind="tool", tool="draft_followup", arguments={"company_id": "C-1002", "summary": "绕过"} ),
    )
    assert harness.review.list_rows() == []
    assert steps[-1].result == "denied"
