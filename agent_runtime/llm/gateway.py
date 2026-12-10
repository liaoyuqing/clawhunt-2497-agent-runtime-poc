"""私有模型网关适配器（演示模式）。

只在 AGENT_LLM_MODE=gateway 且 URL/TOKEN 齐备时构造；默认的 Mock 模式不会实例化它。
密钥只从环境变量读入内存，不写日志、不进审计摘要。
"""
from __future__ import annotations

import json
import urllib.request
from typing import Any, Mapping, Sequence

from ..config import Settings
from ..errors import AgentRuntimeError, ConfigError
from .base import Decision


class GatewayLLM:
    def __init__(self, settings: Settings, *, timeout: float = 30.0) -> None:
        if settings.llm_mode != "gateway":
            raise ConfigError("GatewayLLM 只能在 AGENT_LLM_MODE=gateway 时构造")
        if not settings.gateway_url or not settings.gateway_token:
            raise ConfigError("gateway 模式缺少 URL 或 token")
        self._url = settings.gateway_url
        self._token = settings.gateway_token
        self._model = settings.gateway_model
        self._timeout = timeout
        self.name = f"gateway:{self._model}"

    def decide(
        self,
        *,
        prompt: str,
        tools: Sequence[Mapping[str, Any]],
        history: Sequence[Mapping[str, Any]],
    ) -> Decision:
        payload = json.dumps(
            {"model": self._model, "prompt": prompt, "tools": list(tools), "history": list(history)},
            ensure_ascii=False,
        ).encode("utf-8")
        request = urllib.request.Request(
            self._url,
            data=payload,
            method="POST",
            headers={"Content-Type": "application/json", "X-Auth-Token": self._token},
        )
        try:
            with urllib.request.urlopen(request, timeout=self._timeout) as response:
                body = json.loads(response.read().decode("utf-8"))
        except Exception as exc:  # 网络与协议错误统一收敛，不泄露 token
            raise AgentRuntimeError("私有模型网关调用失败") from exc

        usage = body.get("usage") or {}
        if body.get("type") == "tool":
            return Decision(
                kind="tool",
                tool=str(body.get("tool", "")),
                arguments=dict(body.get("arguments") or {}),
                prompt_tokens=int(usage.get("prompt_tokens", 0)),
                completion_tokens=int(usage.get("completion_tokens", 0)),
            )
        if body.get("type") == "final":
            return Decision(
                kind="final",
                content=str(body.get("content", "")),
                prompt_tokens=int(usage.get("prompt_tokens", 0)),
                completion_tokens=int(usage.get("completion_tokens", 0)),
            )
        raise AgentRuntimeError("私有模型网关返回了未知决策类型")


__all__ = ["GatewayLLM"]
