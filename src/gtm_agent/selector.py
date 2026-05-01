"""Interactive picker for account, container, and workspace.

Resolves user-provided "auto" sentinels into the GTM resource path used by
every downstream call: ``accounts/{accountId}/containers/{containerId}/workspaces/{workspaceId}``.
"""

from __future__ import annotations

import typer
from rich.console import Console
from rich.table import Table

from gtm_agent.client import GTMClient
from gtm_agent.logging import get_logger

log = get_logger(__name__)

DEFAULT_WORKSPACE_NAME = "Default Workspace"


def _format_account_table(accounts: list[dict]) -> Table:
    table = Table(title="Accounts")
    table.add_column("#", justify="right")
    table.add_column("accountId")
    table.add_column("name")
    for i, acc in enumerate(accounts, start=1):
        table.add_row(str(i), str(acc.get("accountId", "")), str(acc.get("name", "")))
    return table


def _format_container_table(containers: list[dict]) -> Table:
    table = Table(title="Containers")
    table.add_column("#", justify="right")
    table.add_column("publicId")
    table.add_column("containerId")
    table.add_column("name")
    for i, cont in enumerate(containers, start=1):
        table.add_row(
            str(i),
            str(cont.get("publicId", "")),
            str(cont.get("containerId", "")),
            str(cont.get("name", "")),
        )
    return table


def _format_workspace_table(workspaces: list[dict]) -> Table:
    table = Table(title="Workspaces")
    table.add_column("#", justify="right")
    table.add_column("workspaceId")
    table.add_column("name")
    for i, ws in enumerate(workspaces, start=1):
        table.add_row(str(i), str(ws.get("workspaceId", "")), str(ws.get("name", "")))
    return table


def _prompt_index(prompt_text: str, count: int) -> int:
    while True:
        raw = typer.prompt(prompt_text)
        try:
            idx = int(str(raw).strip())
        except (TypeError, ValueError):
            typer.echo(f"Not a number: {raw!r}")
            continue
        if 1 <= idx <= count:
            return idx - 1
        typer.echo(f"Out of range; pick 1..{count}")


def resolve_workspace_path(
    client: GTMClient,
    account_id: str,
    container_id: str,
    workspace_id: str = "auto",
) -> str:
    console = Console()

    if account_id == "auto":
        accounts = client.list_accounts()
        if not accounts:
            raise RuntimeError("No GTM accounts visible to this credential.")
        if len(accounts) == 1:
            resolved_account_id = str(accounts[0]["accountId"])
        else:
            console.print(_format_account_table(accounts))
            idx = _prompt_index("Pick an account by number", len(accounts))
            resolved_account_id = str(accounts[idx]["accountId"])
    else:
        resolved_account_id = account_id

    account_path = f"accounts/{resolved_account_id}"

    if container_id == "auto":
        containers = client.list_containers(account_path)
        if not containers:
            raise RuntimeError(f"No containers in {account_path}.")
        if len(containers) == 1:
            resolved_container_id = str(containers[0]["containerId"])
        else:
            console.print(_format_container_table(containers))
            idx = _prompt_index("Pick a container by number", len(containers))
            resolved_container_id = str(containers[idx]["containerId"])
    else:
        containers = client.list_containers(account_path)
        match = None
        for cont in containers:
            if str(cont.get("publicId")) == container_id:
                match = cont
                break
            if str(cont.get("containerId")) == container_id:
                match = cont
                break
        if match is None:
            raise RuntimeError(
                f"Container {container_id!r} not found in {account_path}; "
                f"checked publicId and containerId."
            )
        resolved_container_id = str(match["containerId"])

    container_path = f"{account_path}/containers/{resolved_container_id}"

    if workspace_id == "auto":
        workspaces = client.list_workspaces(container_path)
        if not workspaces:
            raise RuntimeError(f"No workspaces in {container_path}.")
        match = None
        for ws in workspaces:
            if ws.get("name") == DEFAULT_WORKSPACE_NAME:
                match = ws
                break
        if match is None:
            match = workspaces[0]
        resolved_workspace_id = str(match["workspaceId"])
    else:
        resolved_workspace_id = workspace_id

    return f"{container_path}/workspaces/{resolved_workspace_id}"
