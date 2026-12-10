"""环境变量配置。

密钥只从环境变量读取，不写默认值、不落盘、不写日志；缺失时抛 ConfigError（只报变量名）。
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Mapping

from .errors import ConfigError

VALID_LLM_MODES = ("mock", "gateway")


@dataclass(frozen=True)
class Settings:
    database_url: str
    llm_mode: str = "mock"
    gateway_url: str = ""
    gateway_token: str = ""
    gateway_model: str = "private-gateway"


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    source: Mapping[str, str] = os.environ if env is None else env
    database_url = (source.get("DATABASE_URL") or "").strip()
    if not database_url:
        raise ConfigError("DATABASE_URL 未设置（示例见 .env.example；不要提交真实口令）")

    mode = (source.get("AGENT_LLM_MODE") or "mock").strip().lower()
    if mode not in VALID_LLM_MODES:
        raise ConfigError("AGENT_LLM_MODE 只能是 mock 或 gateway")

    gateway_url = (source.get("AGENT_LLM_GATEWAY_URL") or "").strip()
    gateway_token = (source.get("AGENT_LLM_GATEWAY_TOKEN") or "").strip()
    gateway_model = (source.get("AGENT_LLM_GATEWAY_MODEL") or "private-gateway").strip()

    if mode == "gateway":
        missing = [
            name
            for name, value in (
                ("AGENT_LLM_GATEWAY_URL", gateway_url),
                ("AGENT_LLM_GATEWAY_TOKEN", gateway_token),
            )
            if not value
        ]
        if missing:
            raise ConfigError("gateway 模式缺少环境变量：" + ", ".join(missing))

    return Settings(
        database_url=database_url,
        llm_mode=mode,
        gateway_url=gateway_url,
        gateway_token=gateway_token,
        gateway_model=gateway_model,
    )


__all__ = ["Settings", "VALID_LLM_MODES", "load_settings"]
