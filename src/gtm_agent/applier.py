"""Apply a Plan to a GTM workspace.

Executes actions in dependency order: built-in variables, then user-defined
variables, then triggers, then tags. Resolves trigger names referenced from
tags into the GTM IDs minted at create time. Surfaces 409 conflicts as
either an error (default) or a PATCH (when ``allow_update=True``).
"""

from __future__ import annotations

import re
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any

from gtm_agent.client import GTMClient
from gtm_agent.logging import get_logger
from gtm_agent.planner import Action, Plan, ResourceKind
from gtm_agent.spec import Spec

log = get_logger(__name__)

_EXEC_ORDER: dict[ResourceKind, int] = {
    "built_in_variable": 0,
    "variable": 1,
    "trigger": 2,
    "tag": 3,
}

_VAR_REF_RE = re.compile(r"\{\{([^}]+)\}\}")


@dataclass
class ApplyResult:
    created: list[Action] = field(default_factory=list)
    updated: list[Action] = field(default_factory=list)
    no_op: list[Action] = field(default_factory=list)
    errors: list[tuple[Action, Exception]] = field(default_factory=list)


def _http_error_status(exc: Exception) -> int | None:
    resp = getattr(exc, "resp", None)
    if resp is not None:
        status = getattr(resp, "status", None)
        if status is not None:
            try:
                return int(status)
            except (TypeError, ValueError):
                return None
    status = getattr(exc, "status", None)
    if status is not None:
        try:
            return int(status)
        except (TypeError, ValueError):
            return None
    status_code = getattr(exc, "status_code", None)
    if status_code is not None:
        try:
            return int(status_code)
        except (TypeError, ValueError):
            return None
    return None


class Applier:
    def __init__(
        self,
        client: GTMClient,
        plan: Plan,
        spec: Spec,
        *,
        allow_update: bool = False,
    ) -> None:
        self.client = client
        self.plan = plan
        self.spec = spec
        self.allow_update = allow_update
        self._name_to_id: dict[tuple[str, str], str] = {}
        self._known_variable_names: set[str] = set()
        self._existing_state: dict[ResourceKind, list[dict]] = {
            "built_in_variable": [],
            "variable": [],
            "trigger": [],
            "tag": [],
        }

    def _seed_from_state(self) -> None:
        for action in self.plan.actions:
            if action.current is None:
                continue
            current = action.current
            kind = action.resource_kind
            if kind == "built_in_variable":
                continue
            id_field = {
                "variable": "variableId",
                "trigger": "triggerId",
                "tag": "tagId",
            }[kind]
            resource_id = current.get(id_field)
            name = current.get("name")
            if isinstance(resource_id, str) and isinstance(name, str):
                self._name_to_id[(kind, name)] = resource_id
            self._existing_state[kind].append(current)

        for var in self.spec.variables:
            self._known_variable_names.add(var.name)
        for existing_var in self._existing_state["variable"]:
            n = existing_var.get("name")
            if isinstance(n, str):
                self._known_variable_names.add(n)

    def _resolve_trigger_refs_in_body(self, body: dict, action: Action) -> dict | None:
        body = deepcopy(body)
        for field_name in ("firingTriggerId", "blockingTriggerId"):
            names = body.get(field_name)
            if not isinstance(names, list):
                continue
            resolved: list[str] = []
            for name in names:
                if not isinstance(name, str):
                    resolved.append(str(name))
                    continue
                key = ("trigger", name)
                if key in self._name_to_id:
                    resolved.append(self._name_to_id[key])
                elif name.isdigit():
                    resolved.append(name)
                else:
                    log.error(
                        "Tag %r references unknown trigger %r; skipping.",
                        action.name,
                        name,
                    )
                    return None
            body[field_name] = resolved
        return body

    def _create_or_patch(
        self,
        action: Action,
        workspace_path: str,
        body: dict,
        result: ApplyResult,
    ) -> None:
        kind = action.resource_kind
        create_method = {
            "variable": self.client.create_variable,
            "trigger": self.client.create_trigger,
            "tag": self.client.create_tag,
        }[kind]
        update_method = {
            "variable": self.client.update_variable,
            "trigger": self.client.update_trigger,
            "tag": self.client.update_tag,
        }[kind]
        id_field = {
            "variable": "variableId",
            "trigger": "triggerId",
            "tag": "tagId",
        }[kind]

        try:
            response = create_method(workspace_path, body)
        except Exception as exc:
            if _http_error_status(exc) == 409:
                if not self.allow_update:
                    raise RuntimeError(
                        f"Resource {action.name!r} already exists in workspace; "
                        f"pass --allow-update to PATCH it instead, or rename in "
                        f"your spec to avoid the conflict."
                    ) from exc
                if action.current is None:
                    log.error(
                        "409 on create of %r but no current resource captured; cannot PATCH.",
                        action.name,
                    )
                    result.errors.append((action, exc))
                    return
                path = action.current.get("path")
                if not isinstance(path, str):
                    log.error(
                        "409 on create of %r and current resource has no path; cannot PATCH.",
                        action.name,
                    )
                    result.errors.append((action, exc))
                    return
                response = update_method(path=path, body=body)
                if isinstance(response, dict):
                    rid = response.get(id_field)
                    if isinstance(rid, str):
                        self._name_to_id[(kind, action.name)] = rid
                result.updated.append(action)
                return
            raise

        if isinstance(response, dict):
            rid = response.get(id_field)
            if isinstance(rid, str):
                self._name_to_id[(kind, action.name)] = rid
        result.created.append(action)

    def _patch_existing(
        self,
        action: Action,
        body: dict,
        result: ApplyResult,
    ) -> None:
        kind = action.resource_kind
        update_method = {
            "variable": self.client.update_variable,
            "trigger": self.client.update_trigger,
            "tag": self.client.update_tag,
        }[kind]
        id_field = {
            "variable": "variableId",
            "trigger": "triggerId",
            "tag": "tagId",
        }[kind]

        if action.current is None or not isinstance(action.current.get("path"), str):
            log.error("Cannot update %r without a known path.", action.name)
            result.errors.append(
                (action, RuntimeError(f"missing path for update of {action.name!r}"))
            )
            return
        path = action.current["path"]
        response = update_method(path=path, body=body)
        if isinstance(response, dict):
            rid = response.get(id_field)
            if isinstance(rid, str):
                self._name_to_id[(kind, action.name)] = rid
        result.updated.append(action)

    def _scan_dangling_refs(self) -> None:
        known = set(self._known_variable_names)

        def _walk(value: Any) -> None:
            if isinstance(value, str):
                for match in _VAR_REF_RE.findall(value):
                    name = match.strip()
                    if name.startswith("_"):
                        continue
                    if name in known:
                        continue
                    log.warning(
                        "Reference to unknown variable {{%s}}; GTM will accept it "
                        "but version validation may fail.",
                        name,
                    )
            elif isinstance(value, list):
                for item in value:
                    _walk(item)
            elif isinstance(value, dict):
                for v in value.values():
                    _walk(v)

        for var in self.spec.variables:
            _walk(var.to_api_payload())
        for trig in self.spec.triggers:
            _walk(trig.to_api_payload())
        for tag in self.spec.tags:
            _walk(tag.to_api_payload())

    def apply(self, workspace_path: str) -> ApplyResult:
        self._seed_from_state()
        result = ApplyResult()

        ordered = sorted(
            self.plan.actions,
            key=lambda a: _EXEC_ORDER.get(a.resource_kind, 99),
        )

        biv_types_to_enable: list[str] = []
        for action in ordered:
            if action.resource_kind != "built_in_variable":
                continue
            if action.kind == "create" and action.spec_payload is not None:
                biv_types_to_enable.append(action.spec_payload["type"])
            elif action.kind == "no_op":
                result.no_op.append(action)
        if biv_types_to_enable:
            try:
                self.client.enable_built_in_variables(workspace_path, types=biv_types_to_enable)
                for action in ordered:
                    if action.resource_kind == "built_in_variable" and action.kind == "create":
                        result.created.append(action)
            except Exception as exc:
                for action in ordered:
                    if action.resource_kind == "built_in_variable" and action.kind == "create":
                        result.errors.append((action, exc))

        for action in ordered:
            kind = action.resource_kind
            if kind == "built_in_variable":
                continue
            if action.kind == "no_op":
                result.no_op.append(action)
                continue
            if action.spec_payload is None:
                continue

            body = action.spec_payload
            if kind == "tag":
                resolved = self._resolve_trigger_refs_in_body(body, action)
                if resolved is None:
                    result.errors.append((action, RuntimeError("unresolved trigger reference")))
                    continue
                body = resolved

            try:
                if action.kind == "create":
                    self._create_or_patch(action, workspace_path, body, result)
                elif action.kind == "update":
                    self._patch_existing(action, body, result)
            except RuntimeError:
                raise
            except Exception as exc:
                log.exception("Failed to %s %s %r", action.kind, kind, action.name)
                result.errors.append((action, exc))

        self._scan_dangling_refs()
        return result


__all__ = ["Applier", "ApplyResult"]
