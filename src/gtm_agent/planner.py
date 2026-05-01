"""Plan workspace changes by diffing a Spec against fetched workspace state.

Produces a list of typed Actions (create / update / no_op) that the applier
consumes. The diff is purely in-memory: ``fetch_state`` does the API reads;
``compare`` and ``render_plan`` are pure functions over already-fetched data.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from typing import Literal

from rich.console import Console
from rich.table import Table

from gtm_agent.client import GTMClient
from gtm_agent.logging import get_logger
from gtm_agent.spec import Spec

log = get_logger(__name__)


ResourceKind = Literal["built_in_variable", "variable", "trigger", "tag"]
ActionKind = Literal["create", "update", "no_op"]


_STRIPPED_TOP_LEVEL_KEYS = {
    "accountId",
    "containerId",
    "workspaceId",
    "variableId",
    "triggerId",
    "tagId",
    "path",
    "fingerprint",
    "tagManagerUrl",
    "parentFolderId",
    "monitoringMetadata",
    "consentSettings",
    "liveOnly",
    "paused",
    "tagFiringOption",
}


@dataclass
class WorkspaceState:
    built_in_variables: list[dict] = field(default_factory=list)
    variables: list[dict] = field(default_factory=list)
    triggers: list[dict] = field(default_factory=list)
    tags: list[dict] = field(default_factory=list)


@dataclass
class Action:
    kind: ActionKind
    resource_kind: ResourceKind
    name: str
    spec_payload: dict | None
    current: dict | None


@dataclass
class Plan:
    actions: list[Action]

    def summary(self) -> dict[tuple[str, str], int]:
        out: dict[tuple[str, str], int] = {}
        for a in self.actions:
            key = (a.kind, a.resource_kind)
            out[key] = out.get(key, 0) + 1
        return out

    def is_empty(self) -> bool:
        return all(a.kind == "no_op" for a in self.actions) or not self.actions


def fetch_state(client: GTMClient, workspace_path: str) -> WorkspaceState:
    return WorkspaceState(
        built_in_variables=list(client.list_built_in_variables(workspace_path) or []),
        variables=list(client.list_variables(workspace_path) or []),
        triggers=list(client.list_triggers(workspace_path) or []),
        tags=list(client.list_tags(workspace_path) or []),
    )


def _sort_parameter_list(params: list[dict]) -> list[dict]:
    sorted_params = sorted(params, key=lambda p: str(p.get("key", "")))
    out: list[dict] = []
    for p in sorted_params:
        clone = dict(p)
        if isinstance(clone.get("list"), list):
            clone["list"] = _sort_parameter_list(clone["list"])
        if isinstance(clone.get("map"), list):
            clone["map"] = _sort_parameter_list(clone["map"])
        out.append(clone)
    return out


def _condition_sort_key(cond: dict) -> str:
    params = cond.get("parameter") or []
    if params:
        first = params[0]
        return f"{cond.get('type', '')}|{first.get('key', '')}|{first.get('value', '')}"
    return str(cond.get("type", ""))


def _sort_condition_list(conds: list[dict]) -> list[dict]:
    sorted_conds = sorted(conds, key=_condition_sort_key)
    out: list[dict] = []
    for c in sorted_conds:
        clone = dict(c)
        if isinstance(clone.get("parameter"), list):
            clone["parameter"] = _sort_parameter_list(clone["parameter"])
        out.append(clone)
    return out


def _normalize(payload: dict) -> dict:
    work = deepcopy(payload)
    for key in list(work.keys()):
        if key in _STRIPPED_TOP_LEVEL_KEYS:
            del work[key]

    if isinstance(work.get("parameter"), list):
        work["parameter"] = _sort_parameter_list(work["parameter"])

    for key in ("firingTriggerId", "blockingTriggerId"):
        if isinstance(work.get(key), list):
            work[key] = sorted(str(x) for x in work[key])

    for key in ("customEventFilter", "filter"):
        if isinstance(work.get(key), list):
            work[key] = _sort_condition_list(work[key])

    return work


def _diff_named(
    spec_items: list,
    state_items: list[dict],
    resource_kind: ResourceKind,
) -> list[Action]:
    by_name: dict[str, dict] = {}
    for item in state_items:
        name = item.get("name")
        if isinstance(name, str):
            by_name[name] = item

    actions: list[Action] = []
    for spec_item in spec_items:
        spec_payload = spec_item.to_api_payload()
        name = spec_payload["name"]
        current = by_name.get(name)
        if current is None:
            actions.append(
                Action(
                    kind="create",
                    resource_kind=resource_kind,
                    name=name,
                    spec_payload=spec_payload,
                    current=None,
                )
            )
            continue
        if _normalize(spec_payload) == _normalize(current):
            actions.append(
                Action(
                    kind="no_op",
                    resource_kind=resource_kind,
                    name=name,
                    spec_payload=spec_payload,
                    current=current,
                )
            )
        else:
            actions.append(
                Action(
                    kind="update",
                    resource_kind=resource_kind,
                    name=name,
                    spec_payload=spec_payload,
                    current=current,
                )
            )
    return actions


def compare(spec: Spec, state: WorkspaceState) -> Plan:
    actions: list[Action] = []

    existing_biv_types = {str(b.get("type")) for b in state.built_in_variables}
    for biv in spec.built_in_variables:
        biv_type = biv.type.value
        if biv_type in existing_biv_types:
            actions.append(
                Action(
                    kind="no_op",
                    resource_kind="built_in_variable",
                    name=biv_type,
                    spec_payload=biv.to_api_payload(),
                    current={"type": biv_type},
                )
            )
        else:
            actions.append(
                Action(
                    kind="create",
                    resource_kind="built_in_variable",
                    name=biv_type,
                    spec_payload=biv.to_api_payload(),
                    current=None,
                )
            )

    actions.extend(_diff_named(spec.variables, state.variables, "variable"))
    actions.extend(_diff_named(spec.triggers, state.triggers, "trigger"))
    actions.extend(_diff_named(spec.tags, state.tags, "tag"))

    return Plan(actions=actions)


_KIND_STYLE = {
    "create": "green",
    "update": "yellow",
    "no_op": "dim",
}


def render_plan(plan: Plan, console: Console | None = None) -> None:
    console = console or Console()
    table = Table(title="Plan")
    table.add_column("Action")
    table.add_column("Kind")
    table.add_column("Name")
    for a in plan.actions:
        style = _KIND_STYLE.get(a.kind, "")
        table.add_row(
            f"[{style}]{a.kind}[/{style}]" if style else a.kind,
            a.resource_kind,
            a.name,
        )
    console.print(table)

    creates = sum(1 for a in plan.actions if a.kind == "create")
    updates = sum(1 for a in plan.actions if a.kind == "update")
    no_ops = sum(1 for a in plan.actions if a.kind == "no_op")
    console.print(f"{creates} to create, {updates} to update, {no_ops} unchanged")


__all__ = [
    "Action",
    "ActionKind",
    "Plan",
    "ResourceKind",
    "WorkspaceState",
    "compare",
    "fetch_state",
    "render_plan",
]
