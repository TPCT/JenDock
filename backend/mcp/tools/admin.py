"""Platform administration: projects, environments, secrets, integrations, users and access.

These mirror the REST routes of the same names so that an ``admin`` token can do through MCP
everything an administrator does in the browser (only the caller's own password, two-factor
and sessions stay browser-only). Every input is validated by the REST request model, and the
policy decides access exactly as it does for REST (``backend.mcp.access``).
"""

from __future__ import annotations

from collections.abc import Mapping

from pydantic import BaseModel
from pydantic import ValidationError as PydanticValidationError

from backend.api.schemas.integrations import (
    CloudflareResponse,
    CloudflareTestResponse,
    DeployKeyCreatedResponse,
    GithubIntegrationResponse,
    IngressReadinessResponse,
    IngressSettingsRequest,
    IngressValuesResponse,
    SetCloudflareTokenRequest,
)
from backend.api.schemas.projects import (
    CreateProjectRequest,
    EnvironmentResponse,
    ProjectResponse,
    UpdateEnvironmentRequest,
    UpdateProjectRequest,
)
from backend.api.schemas.secrets import SecretResponse, SetSecretRequest
from backend.api.schemas.tokens import (
    CreatedTokenResponse,
    CreateTokenRequest,
    TokenPage,
    TokenResponse,
)
from backend.api.schemas.users import (
    CreateUserRequest,
    GrantResponse,
    OneTimePasswordResponse,
    ProjectAccessResponse,
    SetGrantRequest,
    UpdateUserRequest,
    UserSummary,
)
from backend.domain.enums import TokenScope
from backend.domain.errors import PermissionDeniedError, ValidationError
from backend.domain.paging import PageQuery
from backend.mcp import schema
from backend.mcp.registry import Args, JsonSchema, Tool, ToolContext
from backend.services.environments import EnvironmentUpdate
from backend.services.users import ActingUser, UserChange

_A = TokenScope.ADMIN
_ENV: dict[str, JsonSchema] = {"slug": schema.SLUG, "environment": schema.ENVIRONMENT}
_STR: JsonSchema = {"type": "string"}
_NULLABLE_STR: JsonSchema = {"type": ["string", "null"]}
_BOOL: JsonSchema = {"type": "boolean"}
_ID: JsonSchema = {"type": "integer", "minimum": 1}
_STR_LIST: JsonSchema = {"type": "array", "items": {"type": "string"}}
_SECRET_NAME: JsonSchema = {"type": "string", "pattern": "^[A-Z_][A-Z0-9_]{0,127}$"}
_SCOPES: JsonSchema = {
    "type": "array",
    "items": {"type": "string", "enum": [s.value for s in TokenScope]},
}


def _body[M: BaseModel](model: type[M], values: Mapping[str, object], *drop: str) -> M:
    """Validate the tool arguments (minus path-like ``drop`` keys) with a REST request model."""
    try:
        return model.model_validate({k: v for k, v in values.items() if k not in drop})
    except PydanticValidationError as error:
        first = error.errors()[0]
        where = ".".join(str(part) for part in first["loc"]) or "arguments"
        raise ValidationError(f"{where}: {first['msg']}") from None


def _dump(model: BaseModel) -> object:
    return model.model_dump(mode="json")


def _acting(ctx: ToolContext) -> ActingUser:
    return ActingUser(ctx.principal.user_id, ctx.principal.role)


# projects and environments


def create_project(ctx: ToolContext, args: Args) -> object:
    body = _body(CreateProjectRequest, args.values)
    ctx.container.project_service().create(
        body.slug,
        body.name,
        body.repository,
        body.development_branch,
        body.production_branch,
        git_transport=body.git_transport,
        actor=ctx.actor,
    )
    return _dump(ProjectResponse.from_view(ctx.container.project_queries().get(body.slug)))


def update_project(ctx: ToolContext, args: Args) -> object:
    slug = args.text("slug")
    body = _body(UpdateProjectRequest, args.values, "slug")
    ctx.container.project_service().update(
        slug,
        name=body.name,
        repository=body.repository,
        git_transport=body.git_transport,
        actor=ctx.actor,
    )
    return _dump(ProjectResponse.from_view(ctx.container.project_queries().get(slug)))


def update_environment(ctx: ToolContext, args: Args) -> object:
    slug, environment = args.text("slug"), args.environment()
    body = _body(UpdateEnvironmentRequest, args.values, "slug", "environment")
    change = EnvironmentUpdate(
        branch=body.branch,
        auto_deploy=body.auto_deploy,
        auto_stop_hours=body.auto_stop_hours,
        set_auto_stop_hours="auto_stop_hours" in body.model_fields_set,
        compose_project=body.compose_project,
        clear_compose_project=body.clears_compose_project,
        compose_files=body.compose_files,
        compose_env_files=body.compose_env_files,
        services=body.services,
        include_in_backups=body.include_in_backups,
    )
    ctx.container.environment_service().update(slug, environment, change, ctx.actor)
    view = ctx.container.project_queries().environment(slug, environment)
    return _dump(EnvironmentResponse.from_view(view))


# secrets (write-only: values never come back through MCP)


def set_secret(ctx: ToolContext, args: Args) -> object:
    body = _body(SetSecretRequest, {"value": args.values.get("value")})
    info = ctx.container.secrets.set_secret(
        args.text("slug"), args.environment(), args.text("name"), body.value, ctx.actor
    )
    return _dump(SecretResponse.from_info(info))


def delete_secret(ctx: ToolContext, args: Args) -> object:
    ctx.container.secrets.delete_secret(
        args.text("slug"), args.environment(), args.text("name"), ctx.actor
    )
    return {"deleted": args.text("name")}


# integrations: Cloudflare, ingress settings, GitHub webhook and deploy keys


def get_cloudflare(ctx: ToolContext, _args: Args) -> object:
    return _dump(
        CloudflareResponse.from_overview(ctx.container.integrations_service().cloudflare())
    )


def set_cloudflare_token(ctx: ToolContext, args: Args) -> object:
    body = _body(SetCloudflareTokenRequest, args.values)
    service = ctx.container.integrations_service()
    service.set_token(body.token, ctx.actor)
    return _dump(CloudflareResponse.from_overview(service.cloudflare()))


def clear_cloudflare_token(ctx: ToolContext, _args: Args) -> object:
    service = ctx.container.integrations_service()
    service.clear_token(ctx.actor)
    return _dump(CloudflareResponse.from_overview(service.cloudflare()))


def test_cloudflare(ctx: ToolContext, _args: Args) -> object:
    return _dump(
        CloudflareTestResponse.from_test(ctx.container.integrations_service().test(ctx.actor))
    )


def update_ingress_settings(ctx: ToolContext, args: Args) -> object:
    body = _body(IngressSettingsRequest, args.values)
    values = ctx.container.integrations_service().update_settings(body.to_patch(), ctx.actor)
    return _dump(IngressValuesResponse.from_values(values))


def ingress_readiness(ctx: ToolContext, args: Args) -> object:
    overview = ctx.container.integrations_service().readiness(
        args.optional_text("slug"), args.optional_environment()
    )
    return _dump(IngressReadinessResponse.from_overview(overview))


def get_github_integration(ctx: ToolContext, _args: Args) -> object:
    overview = ctx.container.integrations_service().github(
        ctx.container.settings.public_origin, ctx.actor
    )
    return _dump(GithubIntegrationResponse.from_overview(overview))


def create_deploy_key(ctx: ToolContext, args: Args) -> object:
    slug = args.text("slug")
    public = ctx.container.integrations_service().create_deploy_key(slug, ctx.actor)
    return _dump(DeployKeyCreatedResponse(slug=slug, public_key=public))


# users and access


def list_users(ctx: ToolContext, _args: Args) -> object:
    return [_dump(UserSummary.from_user(user)) for user in ctx.container.user_service().list()]


def create_user(ctx: ToolContext, args: Args) -> object:
    body = _body(CreateUserRequest, args.values)
    created = ctx.container.user_service().create_with_generated_password(
        body.username,
        ctx.actor,
        role=body.role,
        display_name=body.display_name,
        email=body.email,
        by=_acting(ctx),
    )
    return _dump(OneTimePasswordResponse.from_created(created))


def update_user(ctx: ToolContext, args: Args) -> object:
    body = _body(UpdateUserRequest, args.values, "user_id")
    change = UserChange(
        display_name=body.display_name, email=body.email, role=body.role, is_active=body.is_active
    )
    user = ctx.container.user_service().update(
        args.integer("user_id"), change, ctx.actor, _acting(ctx)
    )
    return _dump(UserSummary.from_user(user))


def reset_user_password(ctx: ToolContext, args: Args) -> object:
    created = ctx.container.user_service().admin_reset_password(
        args.integer("user_id"), ctx.actor, _acting(ctx)
    )
    return _dump(OneTimePasswordResponse.from_created(created))


def get_project_access(ctx: ToolContext, args: Args) -> object:
    access = ctx.container.access_service().for_project(args.text("slug"))
    return _dump(ProjectAccessResponse.from_access(access))


def set_access_grant(ctx: ToolContext, args: Args) -> object:
    body = _body(SetGrantRequest, args.values, "slug")
    record = ctx.container.access_service().set_grant(
        args.text("slug"),
        body.user_id,
        ctx.actor,
        environment=body.environment,
        service=body.service,
        role=body.role,
        permissions=body.permissions,
        created_by=ctx.principal.user_id,
    )
    return _dump(GrantResponse.from_record(record))


def remove_access_grant(ctx: ToolContext, args: Args) -> object:
    ctx.container.access_service().remove_grant(
        args.text("slug"), args.integer("grant_id"), ctx.actor
    )
    return {"removed": args.integer("grant_id")}


# API tokens of the calling user


def list_tokens(ctx: ToolContext, args: Args) -> object:
    query: PageQuery = args.page_query()
    page = ctx.container.token_service().search(
        query, args.optional_text("state"), ctx.principal.user_id
    )
    return _dump(TokenPage.from_page(page))


def create_token(ctx: ToolContext, args: Args) -> object:
    body = _body(CreateTokenRequest, args.values)
    missing = [scope.value for scope in body.scopes if not ctx.principal.has_scope(scope)]
    if missing:
        raise PermissionDeniedError(f"a token cannot grant scopes it lacks: {', '.join(missing)}")
    created = ctx.container.token_service().create(
        body.name, body.scopes, ctx.principal.user_id, body.expires_at, ctx.actor
    )
    return _dump(CreatedTokenResponse.from_created(created))


def revoke_token(ctx: ToolContext, args: Args) -> object:
    revoked = ctx.container.token_service().revoke(
        args.integer("token_id"), ctx.actor, ctx.principal.user_id
    )
    return _dump(TokenResponse.from_info(revoked))


def _write(  # noqa: PLR0913, PLR0917 - one value per Tool field
    name: str,
    description: str,
    props: Mapping[str, JsonSchema],
    required: list[str],
    handler: object,
    redact: frozenset[str] = frozenset(),
) -> Tool:
    return Tool(
        name,
        description,
        _A,
        schema.obj(props, required),
        handler,  # type: ignore[arg-type]
        read_only=False,
        redact=redact,
    )


def _read(
    name: str,
    description: str,
    props: Mapping[str, JsonSchema],
    required: list[str],
    handler: object,
) -> Tool:
    return Tool(name, description, _A, schema.obj(props, required), handler)  # type: ignore[arg-type]


TOOLS = (
    _write(
        "create_project",
        "Create a project with its development and production environments. git_transport is "
        "'ssh' (deploy key; create it with create_deploy_key) or 'https' (public repositories).",
        {
            "slug": schema.SLUG,
            "name": _STR,
            "repository": schema.described(_STR, "owner/name on GitHub"),
            "development_branch": schema.BRANCH,
            "production_branch": schema.BRANCH,
            "git_transport": {"type": "string", "enum": ["ssh", "https"]},
        },
        ["slug", "name", "repository"],
        create_project,
    ),
    _write(
        "update_project",
        "Change a project's name, repository or git transport (at least one).",
        {
            "slug": schema.SLUG,
            "name": _STR,
            "repository": _STR,
            "git_transport": {"type": "string", "enum": ["ssh", "https"]},
        },
        ["slug"],
        update_project,
    ),
    _write(
        "update_environment",
        "Change an environment: branch, auto_deploy, auto_stop_hours (null clears), "
        "include_in_backups, compose_project (null clears), compose_files, compose_env_files, "
        "services.",
        {
            **_ENV,
            "branch": schema.BRANCH,
            "auto_deploy": _BOOL,
            "auto_stop_hours": {"type": ["integer", "null"], "minimum": 1, "maximum": 168},
            "include_in_backups": _BOOL,
            "compose_project": _NULLABLE_STR,
            "compose_files": _STR_LIST,
            "compose_env_files": _STR_LIST,
            "services": _STR_LIST,
        },
        ["slug", "environment"],
        update_environment,
    ),
    _write(
        "set_secret",
        "Create or rotate an environment secret (pipelines read it with credentials('NAME')). "
        "The value is write-only and is not recorded in the audit log.",
        {**_ENV, "name": _SECRET_NAME, "value": _STR},
        ["slug", "environment", "name", "value"],
        set_secret,
        redact=frozenset({"value"}),
    ),
    _write(
        "delete_secret",
        "Delete an environment secret.",
        {**_ENV, "name": _SECRET_NAME},
        ["slug", "environment", "name"],
        delete_secret,
    ),
    _read(
        "get_cloudflare",
        "Cloudflare integration: whether a token is stored, ingress settings and why domains "
        "cannot be applied yet (if they cannot).",
        {},
        [],
        get_cloudflare,
    ),
    _write(
        "set_cloudflare_token",
        "Store the platform Cloudflare API token (write-only; encrypted by the worker; never "
        "returned or audited).",
        {"token": _STR},
        ["token"],
        set_cloudflare_token,
        redact=frozenset({"token"}),
    ),
    _write(
        "clear_cloudflare_token",
        "Forget the stored Cloudflare token.",
        {},
        [],
        clear_cloudflare_token,
    ),
    _write(
        "test_cloudflare",
        "Verify the stored Cloudflare token and list the zones it can see.",
        {},
        [],
        test_cloudflare,
    ),
    _write(
        "update_ingress_settings",
        "Change acme_email, public_ipv4, public_ipv6 or acme_challenge ('dns-01'/'http-01'); "
        "null restores the default.",
        {
            "acme_email": _NULLABLE_STR,
            "public_ipv4": _NULLABLE_STR,
            "public_ipv6": _NULLABLE_STR,
            "acme_challenge": {"type": ["string", "null"], "enum": ["dns-01", "http-01", None]},
        },
        [],
        update_ingress_settings,
    ),
    Tool(
        "ingress_readiness",
        "Whether domains can be applied (Cloudflare token, host helper, settings); give slug and "
        "environment together to count that environment's own token.",
        TokenScope.READ,
        schema.obj({"slug": schema.SLUG, "environment": schema.ENVIRONMENT}),
        ingress_readiness,
    ),
    _read(
        "get_github_integration",
        "GitHub webhook URL and delivery summary, and every project's deploy key (public half).",
        {},
        [],
        get_github_integration,
    ),
    _write(
        "create_deploy_key",
        "Create a project's SSH deploy key in the worker and return its public key (add it to "
        "the GitHub repository under Settings -> Deploy keys, read-only). Fails if one exists.",
        {"slug": schema.SLUG},
        ["slug"],
        create_deploy_key,
    ),
    _read("list_users", "List every user (owners and admins only).", {}, [], list_users),
    _write(
        "create_user",
        "Create a user with a generated one-time password (returned once).",
        {
            "username": _STR,
            "display_name": _STR,
            "email": _NULLABLE_STR,
            "role": {"type": "string", "enum": ["owner", "admin", "member"]},
        },
        ["username"],
        create_user,
    ),
    _write(
        "update_user",
        "Change a user's display name, email, global role or enabled state.",
        {
            "user_id": _ID,
            "display_name": _NULLABLE_STR,
            "email": _NULLABLE_STR,
            "role": {"type": "string", "enum": ["owner", "admin", "member"]},
            "is_active": _BOOL,
        },
        ["user_id"],
        update_user,
    ),
    _write(
        "reset_user_password",
        "Replace a user's password by a generated one-time password (returned once).",
        {"user_id": _ID},
        ["user_id"],
        reset_user_password,
    ),
    _read(
        "get_project_access",
        "Who may do what on a project (owners/admins and the members' grants).",
        {"slug": schema.SLUG},
        ["slug"],
        get_project_access,
    ),
    _write(
        "set_access_grant",
        "Add or change a member's grant on a project, an environment, or (with service) "
        "container permissions on one compose service.",
        {
            "slug": schema.SLUG,
            "user_id": _ID,
            "environment": schema.ENVIRONMENT,
            "service": _STR,
            "role": {"type": "string", "enum": ["viewer", "developer", "maintainer"]},
            "permissions": {
                "type": "array",
                "items": {"type": "string", "enum": ["logs", "terminal", "actions"]},
            },
        },
        ["slug", "user_id"],
        set_access_grant,
    ),
    _write(
        "remove_access_grant",
        "Remove one access grant of a project.",
        {"slug": schema.SLUG, "grant_id": _ID},
        ["slug", "grant_id"],
        remove_access_grant,
    ),
    _read(
        "list_tokens",
        "List the calling user's API tokens (metadata only). state: active, revoked, expired.",
        {**schema.paging(("created", "name", "last_used")), "state": _STR},
        [],
        list_tokens,
    ),
    _write(
        "create_token",
        "Create an API token for the calling user; only scopes this token holds can be granted. "
        "The value is returned once.",
        {
            "name": _STR,
            "scopes": _SCOPES,
            "expires_at": schema.described(_STR, "ISO-8601 time with a timezone"),
        },
        ["name", "scopes"],
        create_token,
    ),
    _write(
        "revoke_token",
        "Revoke one of the calling user's API tokens.",
        {"token_id": _ID},
        ["token_id"],
        revoke_token,
    ),
)
