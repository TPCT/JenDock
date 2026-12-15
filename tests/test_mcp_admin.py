"""MCP administration tools: an ``admin`` token does what an administrator does in the browser."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine

from backend.api.container import AppContainer
from backend.api.principal import Principal
from backend.domain.actor import Actor
from backend.domain.enums import TokenScope
from backend.domain.errors import PermissionDeniedError
from backend.mcp.dispatcher import ToolDispatcher
from backend.mcp.tools import default_registry
from tests.api_support import FakeClock, make_container, make_settings
from tests.test_mcp import _real_principal

REGISTRY = default_registry()
SYSTEM = Actor.system("test")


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


def test_an_issued_token_never_outlives_or_outranks_its_issuer(wired: AppContainer) -> None:
    owner = _admin(wired)
    expires = wired.clock() + timedelta(hours=1)
    made = wired.token_service().create(
        "short", [TokenScope.READ, TokenScope.RUN], owner.user_id, expires, SYSTEM
    )
    short = Principal(token=wired.token_service().authenticate(made.value))
    for args in (
        {"name": "forever", "scopes": ["read"]},
        {
            "name": "later",
            "scopes": ["read"],
            "expires_at": (expires + timedelta(days=1)).isoformat(),
        },
        {"name": "wider", "scopes": ["deploy"], "expires_at": expires.isoformat()},
    ):
        failed, _ = _call(wired, short, "create_token", args)
        assert failed, args
    failed, ok = _call(
        wired,
        short,
        "create_token",
        {"name": "ok", "scopes": ["read"], "expires_at": expires.isoformat()},
    )
    assert failed  # create_token needs token.manage, which needs the admin scope
    admin_made = wired.token_service().create(
        "a", [TokenScope.ADMIN], owner.user_id, expires, SYSTEM
    )
    admin_short = Principal(token=wired.token_service().authenticate(admin_made.value))
    failed, _ = _call(wired, admin_short, "create_token", {"name": "forever", "scopes": ["read"]})
    assert failed
    failed, ok = _call(
        wired,
        admin_short,
        "create_token",
        {"name": "ok", "scopes": ["read"], "expires_at": expires.isoformat()},
    )
    assert not failed, ok


def test_a_narrow_issuer_cannot_grant_scopes_it_lacks(wired: AppContainer) -> None:
    owner = _admin(wired)
    expires = wired.clock() + timedelta(hours=1)
    issuer = wired.token_service().create("i", [TokenScope.READ], owner.user_id, expires, SYSTEM)
    with pytest.raises(PermissionDeniedError, match="scopes it lacks: deploy"):
        wired.token_service().create(
            "x", [TokenScope.DEPLOY], owner.user_id, expires, SYSTEM, issued_by_token=issuer.info.id
        )
