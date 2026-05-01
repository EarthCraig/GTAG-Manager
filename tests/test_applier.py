from __future__ import annotations

import logging

import pytest

from gtm_agent.applier import Applier
from gtm_agent.planner import Action, Plan
from gtm_agent.spec import (
    BuiltInVariable,
    BuiltInVariableType,
    Parameter,
    ParamType,
    Spec,
    Tag,
    Trigger,
    Variable,
)


class _FakeResp:
    def __init__(self, status: int) -> None:
        self.status = status


class _FakeHttpError(Exception):
    def __init__(self, status: int, content: bytes = b"{}") -> None:
        super().__init__(f"HTTP {status}")
        self.resp = _FakeResp(status)
        self.content = content


def _spec_with(**kwargs) -> Spec:
    payload: dict = {"container": {"account_id": "1", "container_id": "GTM-X"}}
    payload.update(kwargs)
    return Spec.model_validate(payload)


def test_apply_order_built_in_then_var_then_trigger_then_tag(mock_client) -> None:
    spec = _spec_with(
        built_in_variables=[{"type": "pageUrl"}],
        variables=[{"name": "V1", "type": "v"}],
        triggers=[{"name": "T1", "type": "pageview"}],
        tags=[
            {
                "name": "Tag1",
                "type": "gaawe",
                "firing_trigger_id": ["T1"],
            }
        ],
    )

    actions = [
        Action(
            kind="create",
            resource_kind="tag",
            name="Tag1",
            spec_payload=spec.tags[0].to_api_payload(),
            current=None,
        ),
        Action(
            kind="create",
            resource_kind="trigger",
            name="T1",
            spec_payload=spec.triggers[0].to_api_payload(),
            current=None,
        ),
        Action(
            kind="create",
            resource_kind="variable",
            name="V1",
            spec_payload=spec.variables[0].to_api_payload(),
            current=None,
        ),
        Action(
            kind="create",
            resource_kind="built_in_variable",
            name="pageUrl",
            spec_payload={"type": "pageUrl"},
            current=None,
        ),
    ]
    plan = Plan(actions=actions)

    mock_client.create_variable.return_value = {"variableId": "100", "name": "V1"}
    mock_client.create_trigger.return_value = {"triggerId": "200", "name": "T1"}
    mock_client.create_tag.return_value = {"tagId": "300", "name": "Tag1"}
    mock_client.enable_built_in_variables.return_value = {}

    applier = Applier(mock_client, plan, spec)
    applier.apply("accounts/1/containers/2/workspaces/3")

    call_names = [c[0] for c in mock_client.method_calls]
    biv_idx = call_names.index("enable_built_in_variables")
    var_idx = call_names.index("create_variable")
    trig_idx = call_names.index("create_trigger")
    tag_idx = call_names.index("create_tag")

    assert biv_idx < var_idx < trig_idx < tag_idx


def test_tag_firing_trigger_id_resolves_names_to_ids(mock_client) -> None:
    spec = _spec_with(
        triggers=[{"name": "My Trigger", "type": "pageview"}],
        tags=[
            {
                "name": "Tag1",
                "type": "gaawe",
                "firing_trigger_id": ["My Trigger"],
            }
        ],
    )

    actions = [
        Action(
            kind="create",
            resource_kind="trigger",
            name="My Trigger",
            spec_payload=spec.triggers[0].to_api_payload(),
            current=None,
        ),
        Action(
            kind="create",
            resource_kind="tag",
            name="Tag1",
            spec_payload=spec.tags[0].to_api_payload(),
            current=None,
        ),
    ]
    plan = Plan(actions=actions)

    mock_client.create_trigger.return_value = {"triggerId": "42", "name": "My Trigger"}
    mock_client.create_tag.return_value = {"tagId": "99", "name": "Tag1"}

    applier = Applier(mock_client, plan, spec)
    applier.apply("accounts/1/containers/2/workspaces/3")

    create_tag_call = mock_client.create_tag.call_args
    body = (
        create_tag_call.args[1] if len(create_tag_call.args) > 1 else create_tag_call.kwargs["body"]
    )
    assert body["firingTriggerId"] == ["42"]


def test_409_without_allow_update_raises(mock_client) -> None:
    spec = _spec_with(
        tags=[{"name": "Tag1", "type": "gaawe", "firing_trigger_id": []}],
    )
    plan = Plan(
        actions=[
            Action(
                kind="create",
                resource_kind="tag",
                name="Tag1",
                spec_payload=spec.tags[0].to_api_payload(),
                current=None,
            )
        ]
    )
    mock_client.create_tag.side_effect = _FakeHttpError(409)

    applier = Applier(mock_client, plan, spec, allow_update=False)
    with pytest.raises(RuntimeError, match="--allow-update"):
        applier.apply("accounts/1/containers/2/workspaces/3")


def test_409_with_allow_update_patches(mock_client) -> None:
    spec = _spec_with(
        tags=[{"name": "Tag1", "type": "gaawe", "firing_trigger_id": []}],
    )
    current = {
        "name": "Tag1",
        "type": "gaawe",
        "tagId": "55",
        "path": "accounts/1/containers/2/workspaces/3/tags/55",
    }
    plan = Plan(
        actions=[
            Action(
                kind="create",
                resource_kind="tag",
                name="Tag1",
                spec_payload=spec.tags[0].to_api_payload(),
                current=current,
            )
        ]
    )
    mock_client.create_tag.side_effect = _FakeHttpError(409)
    mock_client.update_tag.return_value = {"tagId": "55", "name": "Tag1"}

    applier = Applier(mock_client, plan, spec, allow_update=True)
    result = applier.apply("accounts/1/containers/2/workspaces/3")

    mock_client.update_tag.assert_called_once()
    update_call = mock_client.update_tag.call_args
    assert update_call.kwargs["path"] == current["path"]
    assert "body" in update_call.kwargs
    assert any(a.name == "Tag1" for a in result.updated)


def test_dangling_reference_warning(mock_client, caplog) -> None:
    spec = _spec_with(
        tags=[
            {
                "name": "Tag1",
                "type": "gaawe",
                "parameter": [{"key": "eventName", "type": "template", "value": "{{Unknown Var}}"}],
                "firing_trigger_id": [],
            }
        ]
    )
    plan = Plan(
        actions=[
            Action(
                kind="create",
                resource_kind="tag",
                name="Tag1",
                spec_payload=spec.tags[0].to_api_payload(),
                current=None,
            )
        ]
    )
    mock_client.create_tag.return_value = {"tagId": "1", "name": "Tag1"}

    applier = Applier(mock_client, plan, spec)
    with caplog.at_level(logging.WARNING, logger="gtm_agent.applier"):
        applier.apply("accounts/1/containers/2/workspaces/3")

    combined = " ".join(rec.getMessage() for rec in caplog.records)
    assert "Unknown Var" in combined


def test_pre_existing_resource_id_resolved(mock_client) -> None:
    spec = _spec_with(
        tags=[
            {
                "name": "Tag1",
                "type": "gaawe",
                "firing_trigger_id": ["Existing Trigger"],
            }
        ]
    )

    existing_trigger = {
        "name": "Existing Trigger",
        "type": "pageview",
        "triggerId": "777",
        "path": "accounts/1/containers/2/workspaces/3/triggers/777",
    }
    plan = Plan(
        actions=[
            Action(
                kind="no_op",
                resource_kind="trigger",
                name="Existing Trigger",
                spec_payload=None,
                current=existing_trigger,
            ),
            Action(
                kind="create",
                resource_kind="tag",
                name="Tag1",
                spec_payload=spec.tags[0].to_api_payload(),
                current=None,
            ),
        ]
    )
    mock_client.create_tag.return_value = {"tagId": "1", "name": "Tag1"}

    applier = Applier(mock_client, plan, spec)
    applier.apply("accounts/1/containers/2/workspaces/3")

    create_tag_call = mock_client.create_tag.call_args
    body = (
        create_tag_call.args[1] if len(create_tag_call.args) > 1 else create_tag_call.kwargs["body"]
    )
    assert body["firingTriggerId"] == ["777"]


def test_explicit_update_action_calls_patch(mock_client) -> None:
    spec = _spec_with(
        tags=[{"name": "Tag1", "type": "gaawe", "firing_trigger_id": []}],
    )
    current = {
        "name": "Tag1",
        "type": "gaawe",
        "tagId": "10",
        "path": "accounts/1/containers/2/workspaces/3/tags/10",
    }
    plan = Plan(
        actions=[
            Action(
                kind="update",
                resource_kind="tag",
                name="Tag1",
                spec_payload=spec.tags[0].to_api_payload(),
                current=current,
            )
        ]
    )
    mock_client.update_tag.return_value = {"tagId": "10", "name": "Tag1"}

    applier = Applier(mock_client, plan, spec)
    result = applier.apply("accounts/1/containers/2/workspaces/3")

    mock_client.create_tag.assert_not_called()
    mock_client.update_tag.assert_called_once()
    assert any(a.name == "Tag1" for a in result.updated)


def test_explicit_update_missing_path_recorded_as_error(mock_client) -> None:
    spec = _spec_with(
        tags=[{"name": "Tag1", "type": "gaawe", "firing_trigger_id": []}],
    )
    current = {"name": "Tag1", "type": "gaawe", "tagId": "10"}
    plan = Plan(
        actions=[
            Action(
                kind="update",
                resource_kind="tag",
                name="Tag1",
                spec_payload=spec.tags[0].to_api_payload(),
                current=current,
            )
        ]
    )
    applier = Applier(mock_client, plan, spec)
    result = applier.apply("accounts/1/containers/2/workspaces/3")

    mock_client.update_tag.assert_not_called()
    assert len(result.errors) == 1
    assert result.errors[0][0].name == "Tag1"


def test_built_in_variable_enable_failure_aggregated_to_errors(mock_client) -> None:
    spec = _spec_with(
        built_in_variables=[{"type": "pageUrl"}, {"type": "clickElement"}],
    )
    plan = Plan(
        actions=[
            Action(
                kind="create",
                resource_kind="built_in_variable",
                name="pageUrl",
                spec_payload={"type": "pageUrl"},
                current=None,
            ),
            Action(
                kind="create",
                resource_kind="built_in_variable",
                name="clickElement",
                spec_payload={"type": "clickElement"},
                current=None,
            ),
        ]
    )
    mock_client.enable_built_in_variables.side_effect = RuntimeError("API hiccup")

    applier = Applier(mock_client, plan, spec)
    result = applier.apply("accounts/1/containers/2/workspaces/3")

    assert len(result.errors) == 2
    assert all(a.resource_kind == "built_in_variable" for a, _ in result.errors)
    assert result.created == []


def test_no_op_actions_recorded_in_no_op_list(mock_client) -> None:
    spec = _spec_with(
        variables=[{"name": "V1", "type": "v"}],
        tags=[{"name": "Tag1", "type": "gaawe", "firing_trigger_id": []}],
    )
    plan = Plan(
        actions=[
            Action(
                kind="no_op",
                resource_kind="variable",
                name="V1",
                spec_payload=None,
                current={"variableId": "1", "name": "V1", "type": "v"},
            ),
            Action(
                kind="no_op",
                resource_kind="tag",
                name="Tag1",
                spec_payload=None,
                current={"tagId": "9", "name": "Tag1", "type": "gaawe"},
            ),
        ]
    )
    applier = Applier(mock_client, plan, spec)
    result = applier.apply("accounts/1/containers/2/workspaces/3")

    mock_client.create_variable.assert_not_called()
    mock_client.create_tag.assert_not_called()
    mock_client.update_variable.assert_not_called()
    mock_client.update_tag.assert_not_called()
    assert len(result.no_op) == 2
    assert {a.name for a in result.no_op} == {"V1", "Tag1"}


def test_409_with_allow_update_but_no_current_records_error(mock_client) -> None:
    spec = _spec_with(
        tags=[{"name": "Tag1", "type": "gaawe", "firing_trigger_id": []}],
    )
    plan = Plan(
        actions=[
            Action(
                kind="create",
                resource_kind="tag",
                name="Tag1",
                spec_payload=spec.tags[0].to_api_payload(),
                current=None,
            )
        ]
    )
    mock_client.create_tag.side_effect = _FakeHttpError(409)

    applier = Applier(mock_client, plan, spec, allow_update=True)
    result = applier.apply("accounts/1/containers/2/workspaces/3")

    mock_client.update_tag.assert_not_called()
    assert len(result.errors) == 1
    assert result.errors[0][0].name == "Tag1"


def test_built_in_variable_no_op_recorded(mock_client) -> None:
    spec = _spec_with(built_in_variables=[{"type": "pageUrl"}])
    plan = Plan(
        actions=[
            Action(
                kind="no_op",
                resource_kind="built_in_variable",
                name="pageUrl",
                spec_payload={"type": "pageUrl"},
                current={"type": "pageUrl"},
            )
        ]
    )
    applier = Applier(mock_client, plan, spec)
    result = applier.apply("accounts/1/containers/2/workspaces/3")

    mock_client.enable_built_in_variables.assert_not_called()
    assert len(result.no_op) == 1
    assert result.no_op[0].name == "pageUrl"


def test_unresolvable_firing_trigger_recorded_as_error(mock_client) -> None:
    spec = _spec_with(
        tags=[
            {
                "name": "Tag1",
                "type": "gaawe",
                "firing_trigger_id": ["Nonexistent Trigger"],
            }
        ]
    )
    plan = Plan(
        actions=[
            Action(
                kind="create",
                resource_kind="tag",
                name="Tag1",
                spec_payload=spec.tags[0].to_api_payload(),
                current=None,
            )
        ]
    )
    applier = Applier(mock_client, plan, spec)
    result = applier.apply("accounts/1/containers/2/workspaces/3")

    mock_client.create_tag.assert_not_called()
    assert len(result.errors) == 1
    assert "trigger" in str(result.errors[0][1]).lower()


def test_smoke_imports_exposed() -> None:
    assert BuiltInVariable is not None
    assert BuiltInVariableType is not None
    assert Parameter is not None
    assert ParamType is not None
    assert Tag is not None
    assert Trigger is not None
    assert Variable is not None
