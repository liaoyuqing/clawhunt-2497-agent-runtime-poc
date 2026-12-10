"""S2-IAM 接口桩：身份、角色与数据范围。

对接点：真实部署时把 resolve_principal() 换成 S2-IAM 的 /v1/principals 响应，
其余字段名保持不变（agent_id / initiator_id / org_id / site_id / roles）。
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import FrozenSet, Iterable, Mapping

from .errors import AgentRuntimeError

READ = "read"
DRAFT_WRITE = "draft_write"

ROLE_PERMISSIONS: Mapping[str, FrozenSet[str]] = {
    "agent_reader": frozenset({READ}),
    "agent_drafter": frozenset({READ, DRAFT_WRITE}),
    "agent_admin": frozenset({READ, DRAFT_WRITE}),
}


def permissions_of(roles: Iterable[str]) -> FrozenSet[str]:
    permissions: set[str] = set()
    for role in roles:
        permissions.update(ROLE_PERMISSIONS.get(role, frozenset()))
    return frozenset(permissions)


@dataclass(frozen=True)
class Principal:
    agent_id: str
    initiator_id: str
    org_id: uuid.UUID
    site_id: uuid.UUID
    roles: FrozenSet[str] = frozenset()
    permissions: FrozenSet[str] = field(init=False, default=frozenset())

    def __post_init__(self) -> None:
        object.__setattr__(self, "permissions", permissions_of(self.roles))

    def allows(self, permission: str) -> bool:
        return permission in self.permissions


def principal(
    *,
    agent_id: str,
    initiator_id: str,
    org_id: uuid.UUID,
    site_id: uuid.UUID,
    roles: Iterable[str],
) -> Principal:
    return Principal(
        agent_id=agent_id,
        initiator_id=initiator_id,
        org_id=org_id,
        site_id=site_id,
        roles=frozenset(roles),
    )


def resolve_principal(claims: Mapping[str, object]) -> Principal:
    """从 S2-IAM 的 claims 映射构造主体；缺字段即拒绝，不做任何默认放行。"""
    required = ("agent_id", "initiator_id", "org_id", "site_id", "roles")
    missing = [name for name in required if claims.get(name) in (None, "", [], ())]
    if missing:
        raise AgentRuntimeError("S2-IAM claims 缺少字段：" + ", ".join(missing))
    roles = claims["roles"]
    if isinstance(roles, str):
        roles = [roles]
    return principal(
        agent_id=str(claims["agent_id"]),
        initiator_id=str(claims["initiator_id"]),
        org_id=uuid.UUID(str(claims["org_id"])),
        site_id=uuid.UUID(str(claims["site_id"])),
        roles=[str(role) for role in roles],  # type: ignore[union-attr]
    )


__all__ = [
    "DRAFT_WRITE",
    "READ",
    "ROLE_PERMISSIONS",
    "Principal",
    "permissions_of",
    "principal",
    "resolve_principal",
]
