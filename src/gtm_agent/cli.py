from __future__ import annotations

from pathlib import Path

import typer
from pydantic import ValidationError
from rich.console import Console
from rich.panel import Panel
from rich.tree import Tree

from gtm_agent.applier import Applier
from gtm_agent.auth import AuthConfigError, GoogleAuth
from gtm_agent.client import ApiNotEnabledError, GTMClient
from gtm_agent.logging import get_logger, setup_logging
from gtm_agent.planner import compare, fetch_state, render_plan
from gtm_agent.publisher import publish
from gtm_agent.rate_limit import DailyQuotaExceededError
from gtm_agent.selector import resolve_workspace_path
from gtm_agent.spec import load_spec

app = typer.Typer(
    no_args_is_help=True,
    add_completion=False,
    help=(
        "Configure Google Tag Manager from a YAML spec or interactive Q&A. "
        "Run `gtm-agent auth` first to log in."
    ),
)

console = Console()
err_console = Console(stderr=True)
log = get_logger(__name__)

_ENABLE_API_URL = "https://console.cloud.google.com/apis/library/tagmanager.googleapis.com"

_logging_initialized = False


def _ensure_logging() -> None:
    global _logging_initialized
    if not _logging_initialized:
        setup_logging()
        _logging_initialized = True


def _make_client() -> GTMClient:
    try:
        auth_obj = GoogleAuth()
    except AuthConfigError as exc:
        err_console.print(
            Panel(
                str(exc) + "\n\nHint: cp .env.example .env and fill in the OAuth keys.",
                title="Auth not configured",
                border_style="red",
            )
        )
        raise typer.Exit(code=1) from exc
    creds = auth_obj.load_credentials()
    if creds is None:
        err_console.print("Not authenticated. Run `gtm-agent auth` first.")
        raise typer.Exit(code=1)
    return GTMClient(creds)


def _handle_api_not_enabled(exc: ApiNotEnabledError) -> None:
    err_console.print(
        Panel(
            f"{exc}\n\nEnable URL: {_ENABLE_API_URL}",
            title="Tag Manager API not enabled",
            border_style="red",
        )
    )
    raise typer.Exit(code=2)


def _handle_validation_error(exc: ValidationError, path: Path) -> None:
    err_console.print(f"Spec at {path} is invalid:")
    for err in exc.errors():
        loc = ".".join(str(p) for p in err.get("loc", ()))
        msg = err.get("msg", "")
        err_console.print(f"  {loc}: {msg}")
    raise typer.Exit(code=1)


def _handle_quota_exceeded(exc: DailyQuotaExceededError) -> None:
    err_console.print(str(exc))
    raise typer.Exit(code=2)


def _handle_unexpected(exc: Exception, command: str) -> None:
    log.exception("command_failed", extra={"command": command})
    err_console.print(f"Error: {exc}")
    raise typer.Exit(code=1)


@app.command()
def auth(
    revoke: bool = typer.Option(
        False, "--revoke", help="Delete the cached token and revoke it server-side."
    ),
    client_secrets: Path | None = typer.Option(
        None,
        "--client-secrets",
        help=(
            "Path to a downloaded client_secrets.json. Otherwise reads "
            "GOOGLE_OAUTH_CLIENT_ID/SECRET from env."
        ),
    ),
    no_browser: bool = typer.Option(
        False,
        "--no-browser",
        help="Print the auth URL instead of opening a browser. Use this in WSL/SSH.",
    ),
) -> None:
    _ensure_logging()
    log.info("cli_auth_start", extra={"revoke": revoke, "no_browser": no_browser})
    try:
        if revoke:
            GoogleAuth().revoke()
            console.print("Token revoked.")
            log.info("cli_auth_done", extra={"revoke": True})
            return

        auth_obj = GoogleAuth(client_secrets_path=client_secrets)
        auth_obj.login(no_browser=no_browser)

        claims = auth_obj.get_cached_claims()
        if claims and claims.get("email"):
            console.print(f"Authenticated as {claims['email']}.")
        else:
            console.print("Authenticated.")
        log.info("cli_auth_done", extra={"revoke": False})
    except AuthConfigError as exc:
        err_console.print(
            Panel(
                str(exc) + "\n\nHint: cp .env.example .env and fill in the OAuth keys.",
                title="Auth not configured",
                border_style="red",
            )
        )
        raise typer.Exit(code=1) from exc
    except DailyQuotaExceededError as exc:
        _handle_quota_exceeded(exc)
    except typer.Exit:
        raise
    except Exception as exc:
        _handle_unexpected(exc, "auth")


@app.command()
def whoami() -> None:
    _ensure_logging()
    log.info("cli_whoami_start")
    try:
        claims = GoogleAuth().get_cached_claims()
        if not claims or not claims.get("email"):
            err_console.print("Not authenticated. Run `gtm-agent auth` first.")
            raise typer.Exit(code=1)
        console.print(claims["email"])
        scopes = claims.get("scopes") or []
        for scope in scopes:
            console.print(scope)
        log.info("cli_whoami_done")
    except AuthConfigError:
        # whoami should still print cached claims even if env config is gone;
        # but GoogleAuth() ctor reads env. If that fails, treat as not-auth.
        err_console.print("Not authenticated. Run `gtm-agent auth` first.")
        raise typer.Exit(code=1) from None
    except typer.Exit:
        raise
    except Exception as exc:
        _handle_unexpected(exc, "whoami")


@app.command(name="list")
def list_cmd(
    account: str | None = typer.Option(None, "--account", help="Limit to a specific account ID."),
) -> None:
    _ensure_logging()
    log.info("cli_list_start", extra={"account": account})
    try:
        client = _make_client()
        all_accounts = client.list_accounts()
        if account is not None:
            all_accounts = [a for a in all_accounts if str(a.get("accountId")) == account]
            if not all_accounts:
                err_console.print(f"No account with id {account!r} visible to this credential.")
                raise typer.Exit(code=1)

        tree = Tree("GTM")
        for acc in all_accounts:
            acc_id = str(acc.get("accountId", ""))
            acc_name = str(acc.get("name", ""))
            acc_node = tree.add(f"account {acc_id} ({acc_name})")
            account_path = f"accounts/{acc_id}"
            containers = client.list_containers(account_path)
            for cont in containers:
                cont_id = str(cont.get("containerId", ""))
                cont_public = str(cont.get("publicId", ""))
                cont_name = str(cont.get("name", ""))
                cont_node = acc_node.add(
                    f"container {cont_public} (id={cont_id}, name={cont_name})"
                )
                container_path = f"{account_path}/containers/{cont_id}"
                workspaces = client.list_workspaces(container_path)
                for ws in workspaces:
                    ws_id = str(ws.get("workspaceId", ""))
                    ws_name = str(ws.get("name", ""))
                    cont_node.add(f"workspace {ws_id} ({ws_name})")
        console.print(tree)
        log.info("cli_list_done")
    except ApiNotEnabledError as exc:
        _handle_api_not_enabled(exc)
    except DailyQuotaExceededError as exc:
        _handle_quota_exceeded(exc)
    except typer.Exit:
        raise
    except Exception as exc:
        _handle_unexpected(exc, "list")


@app.command()
def init(
    output: Path = typer.Argument(..., help="Path to write the new spec YAML file."),
) -> None:
    _ensure_logging()
    log.info("cli_init_start", extra={"output": str(output)})
    try:
        account_id = typer.prompt(
            "Account ID (or 'auto' to pick interactively later)", default="auto"
        )
        container_id = typer.prompt("Container ID (e.g. GTM-XXXXXXX)")
        starter = typer.prompt(
            "Starter type [ga4-pageview|ga4-ecommerce]",
            default="ga4-pageview",
        )
        if starter not in {"ga4-pageview", "ga4-ecommerce"}:
            err_console.print(
                f"Unknown starter {starter!r}; expected ga4-pageview or ga4-ecommerce."
            )
            raise typer.Exit(code=1)
        ga4_id = typer.prompt("GA4 measurement ID", default="G-XXXXXXX")

        examples_dir = Path(__file__).resolve().parent.parent.parent / "examples"
        template_path = examples_dir / f"{starter}.yaml"
        if not template_path.exists():
            err_console.print(f"Starter template not found at {template_path}.")
            raise typer.Exit(code=1)

        text = template_path.read_text(encoding="utf-8")
        text = text.replace("GTM-XXXXXXX", container_id)
        text = text.replace("G-XXXXXXX", ga4_id)
        # account_id substitution: example files ship with a placeholder that's
        # commonly the literal "auto" or a numeric placeholder. We only swap if
        # the user gave a non-auto value, and only on the account_id YAML key.
        if account_id != "auto":
            text = text.replace("account_id: auto", f"account_id: {account_id}")

        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(text, encoding="utf-8")

        console.print(
            Panel(
                f"Wrote starter spec to {output}.\n\nNext: gtm-agent plan {output}",
                title="Spec created",
                border_style="green",
            )
        )
        log.info("cli_init_done", extra={"output": str(output), "starter": starter})
    except typer.Exit:
        raise
    except Exception as exc:
        _handle_unexpected(exc, "init")


@app.command(name="plan")
def plan_cmd(
    spec_path: Path = typer.Argument(
        ..., exists=True, readable=True, help="Path to the spec YAML."
    ),
) -> None:
    _ensure_logging()
    log.info("cli_plan_start", extra={"spec_path": str(spec_path)})
    try:
        try:
            spec = load_spec(spec_path)
        except ValidationError as exc:
            _handle_validation_error(exc, spec_path)
            return

        client = _make_client()
        workspace_path = resolve_workspace_path(
            client,
            spec.container.account_id,
            spec.container.container_id,
            spec.container.workspace_id,
        )
        state = fetch_state(client, workspace_path)
        plan = compare(spec, state)
        render_plan(plan, console=console)
        log.info("cli_plan_done", extra={"workspace_path": workspace_path})
    except ApiNotEnabledError as exc:
        _handle_api_not_enabled(exc)
    except DailyQuotaExceededError as exc:
        _handle_quota_exceeded(exc)
    except typer.Exit:
        raise
    except Exception as exc:
        _handle_unexpected(exc, "plan")


@app.command(name="apply")
def apply_cmd(
    spec_path: Path = typer.Argument(..., exists=True, readable=True),
    allow_update: bool = typer.Option(
        False,
        "--allow-update",
        help="Allow updating existing resources by name (PATCH on 409 conflict).",
    ),
    publish_flag: bool = typer.Option(
        False,
        "--publish",
        help="Create a workspace version and publish it after apply.",
    ),
    yes_publish: bool = typer.Option(
        False,
        "--yes-publish",
        help=("Required confirmation flag when --publish is set. Prevents accidental publishes."),
    ),
    version_name: str | None = typer.Option(None, "--version-name"),
    version_notes: str | None = typer.Option(None, "--version-notes"),
) -> None:
    _ensure_logging()
    log.info(
        "cli_apply_start",
        extra={
            "spec_path": str(spec_path),
            "allow_update": allow_update,
            "publish": publish_flag,
            "yes_publish": yes_publish,
        },
    )
    try:
        if publish_flag and not yes_publish:
            err_console.print(
                Panel(
                    "--publish requires the additional --yes-publish flag as a "
                    "confirmation. This is intentional: agents should not "
                    "accidentally ship live container changes.",
                    title="Publish guard",
                    border_style="red",
                )
            )
            raise typer.Exit(code=1)

        try:
            spec = load_spec(spec_path)
        except ValidationError as exc:
            _handle_validation_error(exc, spec_path)
            return

        client = _make_client()
        workspace_path = resolve_workspace_path(
            client,
            spec.container.account_id,
            spec.container.container_id,
            spec.container.workspace_id,
        )
        state = fetch_state(client, workspace_path)
        plan = compare(spec, state)
        render_plan(plan, console=console)

        applier = Applier(client, plan, spec, allow_update=allow_update)
        result = applier.apply(workspace_path)

        console.print(
            f"Applied: {len(result.created)} created, "
            f"{len(result.updated)} updated, "
            f"{len(result.no_op)} unchanged, "
            f"{len(result.errors)} errors."
        )

        if result.errors:
            for action, exc in result.errors:
                err_console.print(f"  error: {action.resource_kind} {action.name!r}: {exc}")
            raise typer.Exit(code=1)

        if publish_flag and yes_publish:
            published = publish(client, workspace_path, name=version_name, notes=version_notes)
            console.print(
                Panel(
                    f"Published version {published.version_id}\n"
                    f"path: {published.version_path}\n"
                    f"url:  {published.container_version_url or '(none)'}",
                    title="Published",
                    border_style="green",
                )
            )

        log.info("cli_apply_done", extra={"workspace_path": workspace_path})
    except ApiNotEnabledError as exc:
        _handle_api_not_enabled(exc)
    except DailyQuotaExceededError as exc:
        _handle_quota_exceeded(exc)
    except typer.Exit:
        raise
    except Exception as exc:
        _handle_unexpected(exc, "apply")


@app.command(name="publish")
def publish_cmd(
    spec_path: Path = typer.Argument(
        ...,
        exists=True,
        readable=True,
        help="Spec path is used only to resolve the workspace; no apply is performed.",
    ),
    name: str | None = typer.Option(None, "--name"),
    notes: str | None = typer.Option(None, "--notes"),
    yes_publish: bool = typer.Option(False, "--yes-publish", help="Required to actually publish."),
) -> None:
    _ensure_logging()
    log.info(
        "cli_publish_start",
        extra={"spec_path": str(spec_path), "yes_publish": yes_publish},
    )
    try:
        if not yes_publish:
            err_console.print(
                Panel(
                    "publish requires --yes-publish as an explicit confirmation. "
                    "This prevents accidental publishes from agents and scripts.",
                    title="Publish guard",
                    border_style="red",
                )
            )
            raise typer.Exit(code=1)

        try:
            spec = load_spec(spec_path)
        except ValidationError as exc:
            _handle_validation_error(exc, spec_path)
            return

        client = _make_client()
        workspace_path = resolve_workspace_path(
            client,
            spec.container.account_id,
            spec.container.container_id,
            spec.container.workspace_id,
        )
        published = publish(client, workspace_path, name=name, notes=notes)
        console.print(
            Panel(
                f"Published version {published.version_id}\n"
                f"path: {published.version_path}\n"
                f"url:  {published.container_version_url or '(none)'}",
                title="Published",
                border_style="green",
            )
        )
        log.info("cli_publish_done", extra={"workspace_path": workspace_path})
    except ApiNotEnabledError as exc:
        _handle_api_not_enabled(exc)
    except DailyQuotaExceededError as exc:
        _handle_quota_exceeded(exc)
    except typer.Exit:
        raise
    except Exception as exc:
        _handle_unexpected(exc, "publish")


__all__ = ["app"]
