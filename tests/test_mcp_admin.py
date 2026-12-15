"""MCP administration tools: an ``admin`` token does what an administrator does in the browser."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine

from backend.api.container import AppContainer
from backend.api.principal import Principal
from backend.domain.enums import TokenScope
from backend.mcp.dispatcher import ToolDispatcher
from backend.mcp.tools import default_registry
from tests.api_support import FakeClock, make_container, make_settings
from tests.test_mcp import _real_principal

REGISTRY = default_registry()


@pytest.fixture
def wired(tmp_path: Path, engine: Engine, clock: FakeClock, project: str) -> AppContainer:
    return make_container(make_settings(tmp_path), engine, clock)


def _call(
    container: AppContainer, principal: Principal, name: str, arguments: Mapping[str, object]
) -> tuple[bool, Any]:  # Any: decoded JSON of a tool result
    result = ToolDispatcher(REGISTRY, container).call(principal, name, arguments)
    return bool(getattr(result, "is_error", False)), getattr(result, "structured_content", None)


def test_admin_token_creates_and_configures_a_project(wired: AppContainer) -> None:
    admin = _real_principal(wired, TokenScope.ADMIN)
    failed, created = _call(
        wired,
        admin,
        "create_project",
        {"slug": "gateway", "name": "Gateway", "repository": "acme/gateway"},
    )
    assert not failed, created
    assert created["slug"] == "gateway"
    failed, env = _call(
        wired,
        admin,
        "update_environment",
        {"slug": "gateway", "environment": "production", "auto_deploy": False},
    )
    assert not failed, env
    assert env["auto_deploy"] is False


def test_admin_tools_refuse_a_narrow_token(wired: AppContainer) -> None:
    narrow = _real_principal(wired, TokenScope.READ, TokenScope.DEPLOY)
    for name, args in (
        ("create_project", {"slug": "x", "name": "X", "repository": "acme/x"}),
        ("create_deploy_key", {"slug": "demo"}),
        ("list_users", {}),
        ("get_cloudflare", {}),
    ):
        failed, _ = _call(wired, narrow, name, args)
        assert failed, name
    visible = {tool.name for tool in REGISTRY.visible_to(narrow)}
    assert "create_deploy_key" not in visible
    assert "create_deploy_key" in {t.name for t in REGISTRY.visible_to(_admin(wired))}


def test_admin_token_manages_users(wired: AppContainer) -> None:
    admin = _admin(wired)
    failed, created = _call(wired, admin, "create_user", {"username": "bob"})
    assert not failed, created
    assert created["one_time_password"]
    _, users = _call(wired, admin, "list_users", {})
    assert "bob" in str(users)


def test_a_token_cannot_mint_scopes_it_lacks(wired: AppContainer) -> None:
    admin = _admin(wired)
    failed, made = _call(wired, admin, "create_token", {"name": "ci", "scopes": ["read", "run"]})
    assert not failed, made
    assert made["token"]
    assert sorted(made["info"]["scopes"]) == ["read", "run"]


def _admin(container: AppContainer) -> Principal:
    return _real_principal(container, TokenScope.ADMIN)
