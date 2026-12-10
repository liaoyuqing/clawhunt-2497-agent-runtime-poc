"""draft_followup：把 AI 草稿写入 review_queue，不发送、不算钱。

处理约定：
- 企业必须落在调用主体的 org/site 范围内（软删除视为不存在）；
- 金额类字段与文本中的金额一律剥离并记入 removed_fields；
- 只写 review_queue 一行，状态固定 pending，等待人工复核。
"""
from __future__ import annotations

import json
import re
from typing import Any

from ..errors import ToolError
from ..iam import DRAFT_WRITE
from .base import (
    DRAFT_WRITE as DRAFT_WRITE_SCOPE,
    BaseTool,
    ToolContext,
    ToolOutcome,
    ToolSpec,
    optional_text,
    require_text,
)

MONEY_KEY_PATTERN = re.compile(r"(amount|price|fee|money|cost|金额|报价|价格|费用)", re.IGNORECASE)
MONEY_TEXT_PATTERN = re.compile(r"(?:[\u00a5\uffe5]\s*\d[\d,\.]*)|(?:\d[\d,\.]*\s*(?:万元|元|分|块))")
MONEY_PLACEHOLDER = "[金额已移除]"

CONTACT_PATTERNS = {
    "email": re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"),
    "mobile": re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"),
    "wechat": re.compile(r"(?:微信|wechat)[号:]?\s*[A-Za-z][-_A-Za-z0-9]{5,19}", re.IGNORECASE),
}


def detect_contacts(*texts: str) -> list[str]:
    flags = []
    for name, pattern in CONTACT_PATTERNS.items():
        if any(pattern.search(text) for text in texts if text):
            flags.append(name)
    return sorted(flags)


def strip_money_text(text: str) -> tuple[str, bool]:
    cleaned, hits = MONEY_TEXT_PATTERN.subn(MONEY_PLACEHOLDER, text)
    return cleaned, hits > 0


class DraftFollowupTool(BaseTool):
    spec = ToolSpec(
        name="draft_followup",
        description="生成跟进记录草稿并写入复核队列 review_queue（draft_write，不对外发送）。",
        scope=DRAFT_WRITE_SCOPE,
        required_permission=DRAFT_WRITE,
        args_schema={
            "company_id": "string，必填，必须在本站点范围内",
            "summary": "string，必填，草稿正文",
            "next_action": "string，可空",
            "due_on": "YYYY-MM-DD，可空",
        },
    )

    def execute(self, ctx: ToolContext, args: dict[str, Any]) -> ToolOutcome:
        company_id = require_text(args, "company_id", 64)
        summary = require_text(args, "summary", 2000)
        next_action = optional_text(args, "next_action", 500)
        due_on = optional_text(args, "due_on", 32)

        company = ctx.backend.get_company(ctx.scope, company_id)
        if company is None:
            raise ToolError("company_not_in_scope", "企业不在当前 org/site 范围内或已软删除")

        removed_fields = sorted(
            name for name in args if MONEY_KEY_PATTERN.search(str(name))
        )
        cleaned_summary, summary_had_money = strip_money_text(summary)
        cleaned_next, next_had_money = strip_money_text(next_action)
        cleaned_due, due_had_money = strip_money_text(due_on)
        if summary_had_money or next_had_money or due_had_money:
            removed_fields.append("money_text")

        contact_flags = detect_contacts(summary, next_action)
        review_note = ("needs_redaction: " + ",".join(contact_flags)) if contact_flags else None

        content = json.dumps(
            {
                "summary": cleaned_summary,
                "next_action": cleaned_next,
                "due_on": cleaned_due,
            },
            ensure_ascii=False,
            sort_keys=True,
        )

        queue_id = ctx.review_queue.enqueue(
            org_id=ctx.principal.org_id,
            site_id=ctx.principal.site_id,
            run_id=ctx.run_id,
            initiator_id=ctx.principal.initiator_id,
            company_id=company_id,
            draft_type="followup",
            content=content,
            created_by=ctx.principal.agent_id,
            review_note=review_note,
        )

        return ToolOutcome(
            summary={
                "tool": self.spec.name,
                "draft_id": str(queue_id),
                "status": "pending",
                "queue": "review_queue",
                "company_id": company_id,
                "company_name": company.name,
                "removed_fields": removed_fields,
                "needs_redaction": bool(contact_flags),
                "redaction_flags": contact_flags,
                "amounts_computed": False,
                "outbound_calls": 0,
                "delivery": "queued_for_human_review",
                "content_preview": content[:200],
            }
        )


__all__ = ["DraftFollowupTool", "MONEY_KEY_PATTERN", "MONEY_TEXT_PATTERN", "strip_money_text"]
