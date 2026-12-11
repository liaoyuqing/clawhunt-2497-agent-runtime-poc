"""agent_run_step.output_summary 的结构化 schema 与终止原因的唯一读法。

需求把审计列清单写死：agent_run 9 个语义列、agent_run_step 7 个语义列，都不含
"终止原因"列，所以原因按 AC2 落在 agent_run_step。但它不是自由文本，而是固定四键的
JSON 对象，键集合与取值都是封闭枚举，可以直接解析、直接断言：

    {"status": "terminated", "error_code": "max_steps_exceeded",
     "reason": "max_steps_exceeded",
     "detail": {"max_steps": 2, "used": 2, "requested_tool": "search_kb"}}

同一份取值有三处可读，三者同源、不会互相打架：
1. 写库：AgentRuntime._record_termination 固定 result="terminated"，output_summary 写本 JSON；
2. 读库：AgentRunStep.termination_reason 与 AgentRun.termination_reason 解析本 JSON；
3. 内存：RunResult.termination_reason 与该 step 行同源。

校验分两层，任何一层越界都在落库前抛 ValueError，进程不会带着脏记录提交：
1. 构造：status / error_code 必须在枚举里，reason 非空，detail 必须是对象；
2. 写库：AuditStore.record_step 对 terminated / denied 行再跑一次 parse_record。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Literal, Mapping

TERMINATE_TOOL_NAME = "runtime.terminate"
OUTPUT_KEYS: frozenset[str] = frozenset({"status", "error_code", "reason", "detail"})
MAX_LENGTH = 600

StepStatus = Literal["terminated", "denied"]
ErrorCode = Literal[
    "max_steps_exceeded",
    "wall_clock_timeout",
    "unregistered_tool",
    "unauthorized_tool",
    "egress_blocked",
    "run_terminated",
]

STATUSES: tuple[str, ...] = ("terminated", "denied")
ERROR_CODES: tuple[str, ...] = (
    "max_steps_exceeded",
    "wall_clock_timeout",
    "unregistered_tool",
    "unauthorized_tool",
    "egress_blocked",
    "run_terminated",
)


@dataclass(frozen=True)
class StepRecord:
    """一条终止/拒绝步骤的结构化载荷；键集合与 error_code 都是封闭枚举。"""

    status: StepStatus
    error_code: ErrorCode
    reason: str
    detail: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.status not in STATUSES:
            raise ValueError(f"status 只能是 {STATUSES}，收到 {self.status!r}")
        if self.error_code not in ERROR_CODES:
            raise ValueError(f"error_code 只能是 {ERROR_CODES}，收到 {self.error_code!r}")
        if not self.reason:
            raise ValueError("reason 不能为空")
        if not isinstance(self.detail, Mapping):
            raise ValueError("detail 必须是 JSON 对象")

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "error_code": self.error_code,
            "reason": self.reason,
            "detail": dict(self.detail),
        }

    def to_json(self, limit: int = MAX_LENGTH) -> str:
        """序列化成合法 JSON；超长时只压缩 detail，四键与 error_code 绝不动。"""
        payload = self.as_dict()
        text = _dumps(payload)
        if len(text) > limit:
            payload["detail"] = {"truncated": True}
            text = _dumps(payload)
        if len(text) > limit:
            payload["reason"] = payload["reason"][:64]
            text = _dumps(payload)
        parse_record(text)  # 兜底：落库的字符串必须过同一套校验
        return text


def _dumps(payload: Mapping[str, Any]) -> str:
    return json.dumps(
        dict(payload), ensure_ascii=False, sort_keys=True, default=str, separators=(",", ":")
    )


def parse_record(text: str) -> dict[str, Any]:
    """写库与读库共用：不是四键 JSON、或枚举越界，直接 ValueError。"""
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"output_summary 不是合法 JSON: {exc}") from exc
    if not isinstance(data, dict) or set(data) != OUTPUT_KEYS:
        raise ValueError(f"output_summary 键集合必须是 {sorted(OUTPUT_KEYS)}")
    if data["status"] not in STATUSES:
        raise ValueError("status 越界: %r" % (data["status"],))
    if data["error_code"] not in ERROR_CODES:
        raise ValueError("error_code 越界: %r" % (data["error_code"],))
    if not isinstance(data["detail"], dict):
        raise ValueError("detail 必须是 JSON 对象")
    return data


def reason_of(text: str | None) -> str | None:
    """从 output_summary 读回终止原因；不是结构化记录就返回 None（不猜、不猜子串）。"""
    if not text:
        return None
    try:
        data = parse_record(text)
    except ValueError:
        return None
    reason = data.get("reason")
    return reason if isinstance(reason, str) and reason else None


__all__ = [
    "ERROR_CODES",
    "ErrorCode",
    "MAX_LENGTH",
    "OUTPUT_KEYS",
    "STATUSES",
    "StepRecord",
    "StepStatus",
    "TERMINATE_TOOL_NAME",
    "parse_record",
    "reason_of",
]
