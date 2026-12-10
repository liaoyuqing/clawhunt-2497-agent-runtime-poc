"""审计摘要的规范化：稳定 JSON、限长、不含不可序列化对象。"""
from __future__ import annotations

import json
from typing import Any

DEFAULT_LIMIT = 600


def compact(value: Any, limit: int = DEFAULT_LIMIT) -> str:
    text = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str, separators=(",", ":"))
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 24)] + "...(truncated)"


def as_dict(value: Any) -> dict:
    if isinstance(value, dict):
        return value
    return {"value": value}


__all__ = ["DEFAULT_LIMIT", "as_dict", "compact"]
