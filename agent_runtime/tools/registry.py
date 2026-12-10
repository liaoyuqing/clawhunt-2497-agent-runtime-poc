"""工具注册表：只允许注册已知权限范围的工具，未注册即不存在。"""
from __future__ import annotations

from typing import Any, Mapping

from ..errors import AgentRuntimeError
from ..iam import DRAFT_WRITE as DRAFT_WRITE_PERMISSION, READ
from .base import DRAFT_WRITE, READ_ONLY, BaseTool
from .draft import DraftFollowupTool
from .readonly import ListEventsTool, SearchCompaniesTool, SearchKbTool

VALID_SCOPES = (READ_ONLY, DRAFT_WRITE)
VALID_PERMISSIONS = (READ, DRAFT_WRITE_PERMISSION)


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, BaseTool] = {}

    def register(self, tool: BaseTool) -> None:
        name = tool.spec.name
        if not name:
            raise AgentRuntimeError("工具必须有名字")
        if name in self._tools:
            raise AgentRuntimeError(f"工具重复注册：{name}")
        if tool.spec.scope not in VALID_SCOPES:
            raise AgentRuntimeError(f"工具 {name} 的 scope 非法：{tool.spec.scope}")
        if tool.spec.required_permission not in VALID_PERMISSIONS:
            raise AgentRuntimeError(f"工具 {name} 的权限声明非法：{tool.spec.required_permission}")
        self._tools[name] = tool

    def get(self, name: str) -> BaseTool | None:
        return self._tools.get(name)

    def names(self) -> list[str]:
        return sorted(self._tools)

    def specs(self) -> list[Mapping[str, Any]]:
        return [
            {
                "name": tool.spec.name,
                "description": tool.spec.description,
                "scope": tool.spec.scope,
                "required_permission": tool.spec.required_permission,
                "args": dict(tool.spec.args_schema),
            }
            for tool in self._tools.values()
        ]


def default_registry() -> ToolRegistry:
    registry = ToolRegistry()
    for tool in (SearchCompaniesTool(), ListEventsTool(), SearchKbTool(), DraftFollowupTool()):
        registry.register(tool)
    return registry


__all__ = ["ToolRegistry", "default_registry"]
