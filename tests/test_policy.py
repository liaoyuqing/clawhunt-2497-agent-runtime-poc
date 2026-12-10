"""工具面与权限面：只有 4 个工具，只读/写队列的边界固定。"""
from __future__ import annotations

from agent_runtime.iam import DRAFT_WRITE, READ, permissions_of, principal
from agent_runtime.tools.registry import default_registry
from agent_runtime.fixtures import ORG_A, SITE_A1


def test_registry_exposes_exactly_four_tools() -> None:
    registry = default_registry()
    assert registry.names() == ["draft_followup", "list_events", "search_companies", "search_kb"]
    specs = {spec["name"]: spec for spec in registry.specs()}
    for name in ("search_companies", "list_events", "search_kb"):
        assert specs[name]["scope"] == "read_only"
        assert specs[name]["required_permission"] == READ
    assert specs["draft_followup"]["scope"] == "draft_write"
    assert specs["draft_followup"]["required_permission"] == DRAFT_WRITE


def test_roles_map_to_permissions() -> None:
    assert permissions_of(["agent_reader"]) == frozenset({READ})
    assert permissions_of(["agent_drafter"]) == frozenset({READ, DRAFT_WRITE})
    assert permissions_of(["unknown_role"]) == frozenset()


def test_principal_scope_fields_are_carried() -> None:
    actor = principal(
        agent_id="agent-x",
        initiator_id="user-x",
        org_id=ORG_A,
        site_id=SITE_A1,
        roles=["agent_reader"],
    )
    assert actor.allows(READ)
    assert not actor.allows(DRAFT_WRITE)
    assert actor.org_id == ORG_A
    assert actor.site_id == SITE_A1
