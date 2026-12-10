"""确定性 Mock LLM：按脚本逐步返回决策，不发任何网络请求。

脚本元素：
    {"type": "tool", "tool": "search_companies", "arguments": {...},
     "prompt_tokens": 11, "completion_tokens": 5, "advance_seconds": 0}
    {"type": "final", "content": "..."}
脚本耗尽后返回 final（"script-exhausted"），保证运行一定收敛。
"""
from __future__ import annotations

from typing import Any, Mapping, Sequence

from ..clock import Clock
from .base import Decision

DEFAULT_PROMPT_TOKENS = 11
DEFAULT_COMPLETION_TOKENS = 5


class MockLLM:
    name = "mock-deterministic-v1"

    def __init__(self, script: Sequence[Mapping[str, Any]], *, clock: Clock | None = None) -> None:
        self._script = [dict(item) for item in script]
        for index, item in enumerate(self._script):
            if item.get("type") not in {"tool", "final"}:
                raise ValueError(f"脚本第 {index + 1} 步的 type 必须是 tool 或 final")
            if item["type"] == "tool" and not item.get("tool"):
                raise ValueError(f"脚本第 {index + 1} 步缺少 tool 名称")
        self._clock = clock
        self._index = 0
        self.calls: list[dict[str, Any]] = []

    def remaining(self) -> int:
        return max(0, len(self._script) - self._index)

    def decide(
        self,
        *,
        prompt: str,
        tools: Sequence[Mapping[str, Any]],
        history: Sequence[Mapping[str, Any]],
    ) -> Decision:
        self.calls.append(
            {
                "step": self._index + 1,
                "tool_names": [tool["name"] for tool in tools],
                "history_len": len(history),
            }
        )
        item: Mapping[str, Any]
        if self._index < len(self._script):
            item = self._script[self._index]
        else:
            item = {"type": "final", "content": "script-exhausted"}
        self._index += 1

        advance = float(item.get("advance_seconds", 0) or 0)
        if advance and self._clock is not None:
            self._clock.advance(advance)

        prompt_tokens = int(item.get("prompt_tokens", DEFAULT_PROMPT_TOKENS))
        completion_tokens = int(item.get("completion_tokens", DEFAULT_COMPLETION_TOKENS))
        if item["type"] == "tool":
            return Decision(
                kind="tool",
                tool=str(item["tool"]),
                arguments=dict(item.get("arguments") or {}),
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
            )
        return Decision(
            kind="final",
            content=str(item.get("content", "")),
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
        )


__all__ = ["MockLLM"]
