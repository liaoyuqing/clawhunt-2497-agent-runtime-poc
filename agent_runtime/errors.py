"""异常类型：配置、工具调用与运行时错误。"""
from __future__ import annotations

from .egress import EgressBlocked


class ConfigError(RuntimeError):
    """环境变量缺失或取值非法。消息里不带任何密钥值。"""


class AgentRuntimeError(RuntimeError):
    """运行时内部错误（输入不合法、状态机异常等）。"""


class ToolError(RuntimeError):
    """工具桩返回的可恢复错误；运行记录 result=error 与 error_code。"""

    def __init__(self, code: str, message: str, *, retryable: bool = False) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.retryable = retryable


__all__ = ["AgentRuntimeError", "ConfigError", "EgressBlocked", "ToolError"]
