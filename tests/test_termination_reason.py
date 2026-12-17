"""AC2/AC4：终止原因以结构化字段落在 agent_run_step 上，并在 ORM 层提供只读派生视图。

需求把审计表结构写死：agent_run 只有 run_id/agent_id/initiator_id/org_id/site_id/
status/started_at/finished_at/total_tokens 这 9 个语义列，不另开 termination_reason
列；终止原因记录在「seq = 工具步数 + 1」的 runtime.terminate 步上。

本文件的断言一律解析 JSON 后精确比对键集合与取值，不做子串匹配：
- 终止步 result 固定 "terminated"，output_summary 是固定四键 JSON；
- AgentRun.termination_reason 是只读派生属性（不是列），取值与 step 行、
  与内存里的 RunResult.termination_reason 恒等。
"""
from __future__ import annotations

import uuid

from sqlalchemy import inspect

from agent_runtime.clock import FakeClock
from agent_runtime.fixtures import ORG_B, SITE_B1
from agent_runtime.harness import Harness
from agent_runtime.iam import principal
from agent_runtime.models import AgentRun, AgentRunStep
from agent_runtime.runtime import RunConfig
from agent_runtime.termination import OUTPUT_KEYS, parse_record
from tests.scenarios import DRAFTER, final, tool

# 需求写死的列清单：agent_run 9 个语义列 + 平台通用 5 列，多一列即视为 schema 偏离。
REQUIREMENT_RUN_COLUMNS = {
    "run_id",
    "agent_id",
    "initiator_id",
    "org_id",
    "site_id",
    "status",
    "started_at",
    "finished_at",
    "total_tokens",
}
PLATFORM_RUN_COLUMNS = {"id", "created_at", "created_by", "updated_at", "deleted_at"}
REQUIREMENT_STEP_COLUMNS = {
    "run_id",
    "seq",
    "tool_name",
    "input_summary",
    "output_summary",
    "latency_ms",
    "result",
}
PLATFORM_STEP_COLUMNS = {"id", "org_id", "site_id", "created_at", "created_by", "updated_at", "deleted_at"}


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


def _assert_terminate_step(steps: list[dict[str, object]], expected_reason: str) -> dict[str, object]:
    """终止步必须是结构化记录：result 固定 terminated，四键 JSON，取值精确。"""
    terminate = steps[-1]
    assert terminate["tool_name"] == "runtime.terminate"
    assert terminate["result"] == "terminated"
    record = parse_record(str(terminate["output_summary"]))
    assert set(record) == OUTPUT_KEYS
    assert record["status"] == "terminated"
    assert record["error_code"] == expected_reason
    assert record["reason"] == expected_reason
    assert isinstance(record["detail"], dict)
    return record


def test_max_steps_reason_is_structured_on_the_terminate_step(harness: Harness) -> None:
    result, steps = _run_and_steps(harness, max_steps=2, timeout_seconds=10, advance=0)

    run = harness.audit.get_run(result.run_id)
    assert run is not None
    assert run["status"] == "terminated"
    assert run["finished_at"] is not None
    assert "termination_reason" not in run  # agent_run 严格按需求 9 列，不加列

    record = _assert_terminate_step(steps, "max_steps_exceeded")
    assert record["detail"]["max_steps"] == 2
    assert record["detail"]["used"] == 2
    assert record["detail"]["requested_tool"] == "search_kb"
    assert terminate_seq_is_last(steps)


def terminate_seq_is_last(steps: list[dict[str, object]]) -> bool:
    assert steps[-1]["seq"] == len(steps)
    assert [step["seq"] for step in steps] == list(range(1, len(steps) + 1))
    return True


def test_wall_clock_timeout_reason_is_structured_on_the_terminate_step(harness: Harness) -> None:
    result, steps = _run_and_steps(harness, max_steps=4, timeout_seconds=2.0, advance=3.0)

    run = harness.audit.get_run(result.run_id)
    assert run is not None
    assert run["status"] == "terminated"
    assert "termination_reason" not in run

    record = _assert_terminate_step(steps, "wall_clock_timeout")
    assert record["detail"]["requested_tool"] == "search_companies"
    assert record["detail"]["elapsed_seconds"] > 2.0
    terminate_seq_is_last(steps)


def test_agent_run_termination_reason_is_a_derived_property(harness: Harness) -> None:
    """ORM 只读派生属性：超步数/超时各返回原因，正常完成返回 None。"""
    over, over_steps = _run_and_steps(harness, max_steps=2, timeout_seconds=10, advance=0)
    with harness.session_factory() as session:
        run = session.get(AgentRun, over.run_id)
        assert run is not None
        assert run.termination_reason == "max_steps_exceeded"
        # 与 step 行、内存结果三者同源，取值恒等
        assert run.termination_reason == over.termination_reason
        step_rows = session.query(AgentRunStep).filter(AgentRunStep.run_id == over.run_id).all()
        assert step_rows[-1].termination_reason == "max_steps_exceeded"
    _assert_terminate_step(over_steps, "max_steps_exceeded")

    timeout, timeout_steps = _run_and_steps(harness, max_steps=4, timeout_seconds=2.0, advance=3.0)
    with harness.session_factory() as session:
        run = session.get(AgentRun, timeout.run_id)
        assert run is not None
        assert run.termination_reason == "wall_clock_timeout"
        assert run.termination_reason == timeout.termination_reason
    _assert_terminate_step(timeout_steps, "wall_clock_timeout")

    done = harness.run(
        principal=DRAFTER,
        script=(tool("search_companies", {"query": "智造"}), final("完成。")),
        config=RunConfig(max_steps=4, timeout_seconds=10),
    )
    assert done.status == "completed"
    assert done.termination_reason is None
    with harness.session_factory() as session:
        run = session.get(AgentRun, done.run_id)
        assert run is not None
        assert run.termination_reason is None
    assert harness.audit.get_termination_reason(done.run_id) is None


def test_termination_reason_property_is_read_only(harness: Harness) -> None:
    """派生属性不带 setter：赋值即报错，保证 agent_run 不会出现可变原因。"""
    result, _ = _run_and_steps(harness, max_steps=2, timeout_seconds=10, advance=0)
    with harness.session_factory() as session:
        run = session.get(AgentRun, result.run_id)
        assert run is not None
        try:
            run.termination_reason = "manually-set"  # type: ignore[misc]
        except AttributeError:
            pass
        else:  # pragma: no cover - 只在派生属性被写成可写时触发
            raise AssertionError("termination_reason 必须只读")


def test_audit_tables_match_the_requirement_column_lists(harness: Harness) -> None:
    """agent_run 9+5、agent_run_step 7+7：一个列都不多，派生属性不占列。"""
    engine = harness.session_factory.kw["bind"]
    inspector = inspect(engine)
    run_columns = {column["name"] for column in inspector.get_columns("agent_run")}
    step_column_map = {column["name"]: column for column in inspector.get_columns("agent_run_step")}
    step_columns = set(step_column_map)
    assert run_columns == REQUIREMENT_RUN_COLUMNS | PLATFORM_RUN_COLUMNS
    assert step_columns == REQUIREMENT_STEP_COLUMNS | PLATFORM_STEP_COLUMNS
    for name in ("org_id", "site_id", "created_by"):
        assert step_column_map[name]["nullable"] is False
    assert "termination_reason" not in run_columns
    assert "termination_reason" not in step_columns


def test_agent_run_step_scope_columns_follow_parent_run(harness: Harness) -> None:
    """AC4：agent_run_step 的 org_id / site_id / created_by 与所属 agent_run 逐行一致。

    写入时沿用所属 agent_run：org_id、site_id 原样带下；created_by 取 agent_run.initiator_id
    （发起人），而 start_run 同时把 initiator_id 写入 agent_run.created_by，因此
    step.created_by == run.initiator_id == run.created_by。覆盖 ok / denied / terminated 步，
    并用组织、站点、发起人各不相同的两个主体验证不是写死值。"""
    other = principal(
        agent_id="agent-09",
        initiator_id="user-09",
        org_id=ORG_B,
        site_id=SITE_B1,
        roles=["agent_drafter"],
    )
    runs = (
        (
            DRAFTER,
            (
                tool("search_companies", {"query": "智造"}),
                tool("send_message", {"to": "all", "text": "群发"}),
                final("完成。"),
            ),
            RunConfig(max_steps=4, timeout_seconds=10),
            "completed",
        ),
        (
            other,
            (tool("list_events", {}), final("完成。")),
            RunConfig(max_steps=4, timeout_seconds=10),
            "completed",
        ),
        (
            DRAFTER,
            (
                tool("search_companies", {"query": "智造"}),
                tool("list_events", {}),
                tool("search_kb", {"q": "SOP"}),
                final("不应到达。"),
            ),
            RunConfig(max_steps=2, timeout_seconds=10),
            "terminated",
        ),
    )
    seen_orgs: set[str] = set()
    for who, script, config, expected_status in runs:
        result = harness.run(principal=who, script=script, config=config, clock=FakeClock())
        assert result.status == expected_status
        run = harness.audit.get_run(result.run_id)
        steps = harness.audit.list_steps(result.run_id)
        assert run is not None and steps
        seen_orgs.add(run["org_id"])
        for step in steps:
            assert set(step) == REQUIREMENT_STEP_COLUMNS | PLATFORM_STEP_COLUMNS
            assert step["org_id"] == run["org_id"] == str(who.org_id)
            assert step["site_id"] == run["site_id"] == str(who.site_id)
            assert step["created_by"] == run["initiator_id"] == run["created_by"] == who.initiator_id
            # 关联列落的是 UUID 类型而不是任意字符串。
            assert uuid.UUID(step["org_id"]) == who.org_id
            assert uuid.UUID(step["site_id"]) == who.site_id
        with harness.session_factory() as session:
            run_row = session.get(AgentRun, result.run_id)
            assert run_row is not None
            step_rows = session.query(AgentRunStep).filter(AgentRunStep.run_id == result.run_id).all()
            assert len(step_rows) == len(steps)
            for row in step_rows:
                assert row.org_id == run_row.org_id == who.org_id
                assert row.site_id == run_row.site_id == who.site_id
                assert row.created_by == run_row.initiator_id == run_row.created_by == who.initiator_id
    assert len(seen_orgs) == 2  # 两个不同组织都各归各的，不是写死值
