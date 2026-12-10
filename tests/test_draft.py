"""AC3：draft_followup 只写 review_queue，不发送、不算钱，并标记疑似联系方式。"""
from __future__ import annotations

import re
from typing import Any

import pytest
from sqlalchemy import event
from sqlalchemy.exc import IntegrityError

from agent_runtime.audit import AuditStore
from agent_runtime.harness import Harness
from agent_runtime.runtime import RunConfig
from tests.scenarios import DRAFTER, final, tool

INSERT_RE = re.compile(r"^\s*INSERT INTO ([\w\.\"]+)", re.IGNORECASE)


def _capture_inserted_tables(harness: Harness) -> tuple[list[str], Any]:
    engine = harness.session_factory.kw["bind"]
    tables: list[str] = []

    def listener(conn, cursor, statement, parameters, context, executemany):  # type: ignore[no-untyped-def]
        match = INSERT_RE.match(statement)
        if match:
            tables.append(match.group(1).strip('"').split(".")[-1])

    event.listen(engine, "after_cursor_execute", listener)

    def stop() -> None:
        event.remove(engine, "after_cursor_execute", listener)

    return tables, stop


def test_run_writes_only_the_three_tables(harness: Harness) -> None:
    tables, stop = _capture_inserted_tables(harness)
    try:
        result = harness.run(
            principal=DRAFTER,
            script=(tool("draft_followup", {"company_id": "C-1001", "summary": "回访记录。"}), final()),
            config=RunConfig(max_steps=4),
        )
    finally:
        stop()

    assert result.status == "completed"
    assert set(tables) == {"agent_run", "agent_run_step", "review_queue"}


def test_multiple_drafts_in_one_run(harness: Harness) -> None:
    result = harness.run(
        principal=DRAFTER,
        script=(
            tool("draft_followup", {"company_id": "C-1001", "summary": "第一次草稿。"}),
            tool("draft_followup", {"company_id": "C-1002", "summary": "第二次草稿。"}),
            final(),
        ),
        config=RunConfig(max_steps=5),
    )

    rows = harness.review.list_rows()
    assert len(rows) == 2
    assert {row["company_id"] for row in rows} == {"C-1001", "C-1002"}
    assert all(row["run_id"] == str(result.run_id) for row in rows)
    assert [step["seq"] for step in harness.audit.list_steps(result.run_id)] == [1, 2, 3]


def test_contact_details_are_kept_but_flagged_for_redaction(harness: Harness) -> None:
    result = harness.run(
        principal=DRAFTER,
        script=(
            tool(
                "draft_followup",
                {
                    "company_id": "C-1001",
                    "summary": "联系人邮箱 ops@example.invalid，手机 13800138000，微信 wx_demo_2026。",
                },
            ),
            final(),
        ),
        config=RunConfig(max_steps=4),
    )

    step = result.tool_steps[0]
    assert step.output["needs_redaction"] is True
    assert step.output["redaction_flags"] == ["email", "mobile", "wechat"]

    row = harness.review.list_rows()[0]
    assert "13800138000" in row["content"]
    assert "ops@example.invalid" in row["content"]
    assert row["status"] == "pending"
    assert row["initiator_id"] == DRAFTER.initiator_id
    assert row["review_note"] == "needs_redaction: email,mobile,wechat"


def test_duplicate_step_seq_is_rejected_by_unique_constraint(harness: Harness) -> None:
    audit = AuditStore(harness.session_factory)
    run_id = __import__("uuid").uuid4()
    audit.start_run(
        run_id=run_id,
        agent_id="agent-01",
        initiator_id="user-01",
        org_id=DRAFTER.org_id,
        site_id=DRAFTER.site_id,
        model_name="mock-deterministic-v1",
    )
    audit.record_step(
        run_id=run_id,
        seq=1,
        tool_name="search_companies",
        input_summary="{}",
        output_summary="{}",
        latency_ms=1,
        result="ok",
    )
    with pytest.raises(IntegrityError):
        audit.record_step(
            run_id=run_id,
            seq=1,
            tool_name="search_kb",
            input_summary="{}",
            output_summary="{}",
            latency_ms=1,
            result="ok",
        )
    assert len(audit.list_steps(run_id)) == 1
