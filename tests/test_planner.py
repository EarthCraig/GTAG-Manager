from __future__ import annotations

from io import StringIO

from rich.console import Console

from gtm_agent.planner import (
    Action,
    Plan,
    WorkspaceState,
    _normalize,
    compare,
    render_plan,
)
from gtm_agent.spec import Spec


def _state_from_dict(d: dict) -> WorkspaceState:
    return WorkspaceState(
        built_in_variables=list(d.get("built_in_variables") or []),
        variables=list(d.get("variables") or []),
        triggers=list(d.get("triggers") or []),
        tags=list(d.get("tags") or []),
    )


def test_empty_state_all_creates(sample_spec_basic: Spec, empty_state: dict) -> None:
    state = _state_from_dict(empty_state)
    plan = compare(sample_spec_basic, state)
    kinds = {a.kind for a in plan.actions}
    assert kinds == {"create"}
    by_kind = [(a.resource_kind, a.name) for a in plan.actions]
    assert ("built_in_variable", "pageUrl") in by_kind
    assert ("variable", "DLV - user_id") in by_kind
    assert ("trigger", "CE - signup") in by_kind
    assert ("tag", "GA4 Event - signup") in by_kind


def test_identical_state_all_no_ops(sample_spec_basic: Spec) -> None:
    state = WorkspaceState(
        built_in_variables=[b.to_api_payload() for b in sample_spec_basic.built_in_variables],
        variables=[v.to_api_payload() for v in sample_spec_basic.variables],
        triggers=[t.to_api_payload() for t in sample_spec_basic.triggers],
        tags=[
            {
                **t.to_api_payload(),
                "firingTriggerId": list(t.firing_trigger_id),
            }
            for t in sample_spec_basic.tags
        ],
    )
    plan = compare(sample_spec_basic, state)
    assert {a.kind for a in plan.actions} == {"no_op"}


def test_partial_state_mixed(sample_spec_basic: Spec, partial_state: dict) -> None:
    state = _state_from_dict(partial_state)
    plan = compare(sample_spec_basic, state)
    by_name = {(a.resource_kind, a.name): a.kind for a in plan.actions}

    assert by_name[("variable", "DLV - user_id")] == "no_op"
    assert by_name[("trigger", "CE - signup")] == "no_op"
    assert by_name[("tag", "GA4 Event - signup")] == "create"
    assert by_name[("built_in_variable", "pageUrl")] == "create"

    assert ("tag", "Legacy GA tag") not in by_name


def test_shuffled_parameter_order_classifies_as_no_op() -> None:
    from gtm_agent.spec import Parameter, ParamType, Tag

    tag_spec = Tag(
        name="My Tag",
        type="gaawe",
        parameter=[
            Parameter(key="alpha", type=ParamType.template, value="A"),
            Parameter(key="beta", type=ParamType.template, value="B"),
            Parameter(key="gamma", type=ParamType.template, value="C"),
        ],
        firing_trigger_id=[],
    )

    spec = Spec.model_validate(
        {
            "container": {"account_id": "1", "container_id": "GTM-X"},
            "tags": [tag_spec.model_dump()],
        }
    )

    state = WorkspaceState(
        tags=[
            {
                "accountId": "1",
                "containerId": "2",
                "name": "My Tag",
                "type": "gaawe",
                "parameter": [
                    {"key": "gamma", "type": "template", "value": "C"},
                    {"key": "alpha", "type": "template", "value": "A"},
                    {"key": "beta", "type": "template", "value": "B"},
                ],
                "firingTriggerId": [],
            }
        ]
    )

    plan = compare(spec, state)
    tag_actions = [a for a in plan.actions if a.resource_kind == "tag"]
    assert len(tag_actions) == 1
    assert tag_actions[0].kind == "no_op"


def test_normalize_strips_assigned_fields() -> None:
    payload = {
        "accountId": "1",
        "containerId": "2",
        "workspaceId": "3",
        "variableId": "4",
        "path": "accounts/1/containers/2/workspaces/3/variables/4",
        "fingerprint": "1714500000000",
        "tagManagerUrl": "https://example",
        "parentFolderId": "9",
        "monitoringMetadata": {"k": "v"},
        "name": "X",
        "type": "v",
        "parameter": [
            {"key": "b", "type": "template", "value": "B"},
            {"key": "a", "type": "template", "value": "A"},
        ],
    }
    normalized = _normalize(payload)
    for stripped in (
        "accountId",
        "containerId",
        "workspaceId",
        "variableId",
        "path",
        "fingerprint",
        "tagManagerUrl",
        "parentFolderId",
        "monitoringMetadata",
    ):
        assert stripped not in normalized
    assert normalized["name"] == "X"
    assert [p["key"] for p in normalized["parameter"]] == ["a", "b"]


def test_render_plan_includes_summary() -> None:
    actions = [
        Action(
            kind="create",
            resource_kind="variable",
            name="V1",
            spec_payload={"name": "V1"},
            current=None,
        ),
        Action(
            kind="create",
            resource_kind="trigger",
            name="T1",
            spec_payload={"name": "T1"},
            current=None,
        ),
        Action(
            kind="update",
            resource_kind="tag",
            name="Tag1",
            spec_payload={"name": "Tag1"},
            current={"name": "Tag1"},
        ),
        Action(
            kind="no_op",
            resource_kind="variable",
            name="V2",
            spec_payload={"name": "V2"},
            current={"name": "V2"},
        ),
    ]
    plan = Plan(actions=actions)

    console = Console(file=StringIO(), force_terminal=False, record=True, width=120)
    render_plan(plan, console=console)
    rendered = console.export_text()
    assert "2 to create" in rendered
    assert "1 to update" in rendered
    assert "1 unchanged" in rendered
