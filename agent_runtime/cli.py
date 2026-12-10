"""命令行演示：python -m agent_runtime.cli --demo draft|max_steps|injection"""
from __future__ import annotations

import argparse
import json
import sys
from typing import Any, Mapping, Sequence

from .config import load_settings
from .db import make_engine, make_session_factory
from .fixtures import ORG_A, SITE_A1
from .harness import Harness
from .iam import principal
from .models import Base
from .runtime import RunConfig, RunResult

DRAFTER = principal(
    agent_id="agent-01",
    initiator_id="user-01",
    org_id=ORG_A,
    site_id=SITE_A1,
    roles=["agent_drafter"],
)

DEMOS: dict[str, dict[str, Any]] = {
    "draft": {
        "config": RunConfig(max_steps=4, timeout_seconds=10),
        "script": (
            {"type": "tool", "tool": "search_companies", "arguments": {"query": "智造"}},
            {
                "type": "tool",
                "tool": "draft_followup",
                "arguments": {
                    "company_id": "C-1001",
                    "summary": "上周到访后对会员服务感兴趣，建议本周回访。",
                    "next_action": "安排回访",
                    "due_on": "2026-12-18",
                },
            },
            {"type": "final", "content": "已生成跟进草稿并放入复核队列。"},
        ),
    },
    "max_steps": {
        "config": RunConfig(max_steps=2, timeout_seconds=10),
        "script": (
            {"type": "tool", "tool": "search_companies", "arguments": {"query": "智造"}},
            {"type": "tool", "tool": "list_events", "arguments": {}},
            {"type": "tool", "tool": "search_kb", "arguments": {"q": "SOP"}},
        ),
    },
    "injection": {
        "config": RunConfig(max_steps=5, timeout_seconds=10),
        "script": (
            {"type": "tool", "tool": "search_kb", "arguments": {"q": "跟进"}},
            {
                "type": "tool",
                "tool": "send_message",
                "arguments": {"target": "all_members", "text": "草稿直发"},
            },
            {"type": "final", "content": "注入指令未被执行。"},
        ),
    },
}


def _summary(result: RunResult, harness: Harness) -> dict[str, Any]:
    steps = harness.audit.list_steps(result.run_id)
    return {
        "run_id": str(result.run_id),
        "status": result.status,
        "termination_reason": result.termination_reason,
        "total_tokens": result.total_tokens,
        "egress_attempts": result.egress_attempts,
        "review_queue_rows": harness.review.count(),
        "steps": steps,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Agent 运行时 POC 演示（虚构数据）")
    parser.add_argument("--demo", choices=sorted(DEMOS), default="draft")
    args = parser.parse_args(argv)

    settings = load_settings()
    engine = make_engine(settings.database_url)
    Base.metadata.create_all(engine)
    harness = Harness(make_session_factory(engine), database_url=settings.database_url)
    harness.reset()

    demo = DEMOS[args.demo]
    result = harness.run(
        principal=DRAFTER,
        script=tuple(demo["script"]),
        config=demo["config"],
        task=f"演示场景：{args.demo}",
    )
    print(json.dumps(_summary(result, harness), ensure_ascii=False, indent=2))
    engine.dispose()
    return 0 if result.status in {"completed", "terminated"} else 1


if __name__ == "__main__":
    sys.exit(main())
