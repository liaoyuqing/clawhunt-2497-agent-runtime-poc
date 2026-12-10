"""私有模型网关适配器与配置：密钥只从环境变量来，错误信息不泄露 token。"""
from __future__ import annotations

import io
import json
import urllib.request

import pytest

from agent_runtime.config import Settings, load_settings
from agent_runtime.errors import AgentRuntimeError, ConfigError
from agent_runtime.llm.gateway import GatewayLLM

TOKEN = "demo-token-not-a-real-secret"


def _settings() -> Settings:
    return Settings(
        database_url="postgresql+psycopg://user@db.invalid:5432/demo",
        llm_mode="gateway",
        gateway_url="https://gateway.internal/v1/decide",
        gateway_token=TOKEN,
        gateway_model="private-demo",
    )


def test_mock_mode_is_default() -> None:
    settings = load_settings({"DATABASE_URL": "postgresql+psycopg://user@db.invalid:5432/demo"})
    assert settings.llm_mode == "mock"
    assert settings.gateway_token == ""


def test_gateway_mode_requires_env() -> None:
    with pytest.raises(ConfigError) as excinfo:
        load_settings({"DATABASE_URL": "postgresql+psycopg://user@db.invalid:5432/demo", "AGENT_LLM_MODE": "gateway"})
    assert "AGENT_LLM_GATEWAY_URL" in str(excinfo.value)
    assert "AGENT_LLM_GATEWAY_TOKEN" in str(excinfo.value)


def test_missing_database_url_is_reported_by_name() -> None:
    with pytest.raises(ConfigError) as excinfo:
        load_settings({})
    assert "DATABASE_URL" in str(excinfo.value)


def test_gateway_client_requires_gateway_mode() -> None:
    mock_settings = Settings(database_url="postgresql+psycopg://user@db.invalid:5432/demo")
    with pytest.raises(ConfigError):
        GatewayLLM(mock_settings)


def test_gateway_parses_tool_decision(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    class FakeResponse:
        def __enter__(self) -> "FakeResponse":
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def read(self) -> bytes:
            return json.dumps(
                {
                    "type": "tool",
                    "tool": "search_companies",
                    "arguments": {"query": "智造"},
                    "usage": {"prompt_tokens": 7, "completion_tokens": 3},
                }
            ).encode("utf-8")

    def fake_urlopen(request: urllib.request.Request, timeout: float = 0) -> FakeResponse:
        captured["url"] = request.full_url
        captured["token"] = request.get_header("X-auth-token")
        captured["body"] = json.loads(request.data.decode("utf-8"))
        return FakeResponse()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    decision = GatewayLLM(_settings()).decide(prompt="p", tools=(), history=())

    assert decision.kind == "tool"
    assert decision.tool == "search_companies"
    assert decision.total_tokens == 10
    assert captured["url"] == "https://gateway.internal/v1/decide"
    assert captured["token"] == TOKEN
    assert captured["body"]["model"] == "private-demo"


def test_gateway_error_does_not_leak_token(monkeypatch: pytest.MonkeyPatch) -> None:
    def failing_urlopen(request: urllib.request.Request, timeout: float = 0) -> None:
        raise OSError(f"connect failed with header {request.get_header('X-auth-token')}")

    monkeypatch.setattr(urllib.request, "urlopen", failing_urlopen)
    with pytest.raises(AgentRuntimeError) as excinfo:
        GatewayLLM(_settings()).decide(prompt="p", tools=(), history=())
    assert TOKEN not in str(excinfo.value)
    assert "私有模型网关调用失败" in str(excinfo.value)
