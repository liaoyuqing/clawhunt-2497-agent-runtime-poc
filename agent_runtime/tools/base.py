"""工具基类、调用上下文与参数解析辅助。"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any, Mapping

from ..audit import ReviewQueueStore
from ..clock import Clock
from ..errors import ToolError
from ..fixtures import Scope, StubBackend
from ..iam import Principal

READ_ONLY = "read_only"
DRAFT_WRITE = "draft_write"


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    scope: str
    required_permission: str
    args_schema: Mapping[str, str]


@dataclass(frozen=True)
class ToolContext:
    principal: Principal
    run_id: uuid.UUID
    backend: StubBackend
    review_queue: ReviewQueueStore
    clock: Clock

    @property
    def scope(self) -> Scope:
        return Scope(org_id=self.principal.org_id, site_id=self.principal.site_id)


@dataclass(frozen=True)
class ToolOutcome:
    summary: Mapping[str, Any]


class BaseTool:
    spec: ToolSpec

    def __call__(self, ctx: ToolContext, args: Mapping[str, Any]) -> ToolOutcome:
        if not isinstance(args, Mapping):
            raise ToolError("invalid_argument", "工具参数必须是一个对象")
        return self.execute(ctx, dict(args))

    def execute(self, ctx: ToolContext, args: dict[str, Any]) -> ToolOutcome:
        raise NotImplementedError


def optional_text(args: Mapping[str, Any], key: str, max_len: int) -> str:
    value = args.get(key)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ToolError("invalid_argument", f"参数 {key} 必须是字符串")
    if len(value) > max_len:
        raise ToolError("invalid_argument", f"参数 {key} 超过 {max_len} 字符上限")
    return value.strip()


def require_text(args: Mapping[str, Any], key: str, max_len: int) -> str:
    value = optional_text(args, key, max_len)
    if not value:
        raise ToolError("invalid_argument", f"缺少必填参数 {key}")
    return value


def bounded_limit(args: Mapping[str, Any], *, default: int, cap: int) -> tuple[int, int, bool]:
    raw = args.get("limit", default)
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise ToolError("invalid_argument", "参数 limit 必须是整数")
    if raw < 1:
        raise ToolError("invalid_argument", "参数 limit 必须大于 0")
    applied = min(raw, cap)
    return applied, raw, applied != raw


def coerce_uuid_str(value: Any) -> str:
    return str(value)


__all__ = [
    "DRAFT_WRITE",
    "READ_ONLY",
    "BaseTool",
    "ToolContext",
    "ToolOutcome",
    "ToolSpec",
    "bounded_limit",
    "optional_text",
    "require_text",
]
