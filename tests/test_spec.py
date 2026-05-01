from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from gtm_agent.spec import (
    BuiltInVariable,
    Condition,
    Parameter,
    ParamType,
    Spec,
    Tag,
    Trigger,
    Variable,
    load_spec,
)

FIXTURES = Path(__file__).parent / "fixtures"


def test_load_basic_spec() -> None:
    spec = load_spec(FIXTURES / "spec_ga4_basic.yaml")

    assert spec.container.account_id == "auto"
    assert spec.container.container_id == "GTM-XXXXXXX"
    assert spec.container.workspace_id == "auto"

    assert len(spec.built_in_variables) == 1
    assert spec.built_in_variables[0].type.value == "pageUrl"

    assert len(spec.variables) == 1
    var = spec.variables[0]
    assert var.name == "DLV - user_id"
    assert var.type == "v"
    assert len(var.parameter) == 2

    assert len(spec.triggers) == 1
    trig = spec.triggers[0]
    assert trig.name == "CE - signup"
    assert trig.type == "customEvent"
    assert trig.custom_event_filter is not None
    assert len(trig.custom_event_filter) == 1

    assert len(spec.tags) == 1
    tag = spec.tags[0]
    assert tag.name == "GA4 Event - signup"
    assert tag.type == "gaawe"
    assert tag.firing_trigger_id == ["CE - signup"]


def test_extra_field_forbidden() -> None:
    bad = {
        "container": {"account_id": "auto", "container_id": "GTM-X"},
        "tags": [
            {
                "name": "x",
                "type": "ga4",
                "parameter": [],
                "firing_trigger_id": [],
                "typoField": "oops",
            }
        ],
    }
    with pytest.raises(ValidationError) as exc_info:
        Spec.model_validate(bad)
    assert "typoField" in str(exc_info.value)


def test_recursive_parameter() -> None:
    p = Parameter(
        key="items",
        type=ParamType.list,
        list=[
            Parameter(
                key="",
                type=ParamType.map,
                map=[
                    Parameter(key="name", type=ParamType.template, value="a"),
                    Parameter(key="qty", type=ParamType.integer, value="1"),
                ],
            ),
            Parameter(
                key="",
                type=ParamType.map,
                map=[
                    Parameter(key="name", type=ParamType.template, value="b"),
                    Parameter(key="qty", type=ParamType.integer, value="2"),
                ],
            ),
        ],
    )
    payload = p.to_api_payload()
    assert payload["key"] == "items"
    assert payload["type"] == "list"
    assert "list" in payload
    assert len(payload["list"]) == 2
    inner = payload["list"][0]
    assert inner["type"] == "map"
    assert "map" in inner
    assert inner["map"][0] == {"key": "name", "type": "template", "value": "a"}
    assert inner["map"][1] == {"key": "qty", "type": "integer", "value": "1"}
    assert "value" not in inner


def test_to_api_payload_camelcase() -> None:
    tag = Tag(
        name="GA4",
        type="gaawe",
        parameter=[Parameter(key="eventName", type=ParamType.template, value="signup")],
        firing_trigger_id=["trig-1"],
        blocking_trigger_id=["trig-2"],
        tag_firing_option="oncePerEvent",
        live_only=True,
    )
    payload = tag.to_api_payload()
    assert "firingTriggerId" in payload
    assert "firing_trigger_id" not in payload
    assert payload["firingTriggerId"] == ["trig-1"]
    assert payload["blockingTriggerId"] == ["trig-2"]
    assert payload["tagFiringOption"] == "oncePerEvent"
    assert payload["liveOnly"] is True

    trig = Trigger(
        name="CE",
        type="customEvent",
        custom_event_filter=[
            Condition(
                type="equals",
                parameter=[Parameter(key="arg0", type=ParamType.template, value="{{_event}}")],
            )
        ],
    )
    tpayload = trig.to_api_payload()
    assert "customEventFilter" in tpayload
    assert "custom_event_filter" not in tpayload


def test_to_api_payload_drops_none() -> None:
    tag = Tag(
        name="GA4",
        type="gaawe",
        parameter=[],
        firing_trigger_id=["t1"],
    )
    payload = tag.to_api_payload()
    assert "blockingTriggerId" not in payload
    assert "tagFiringOption" not in payload
    assert "paused" not in payload
    assert "liveOnly" not in payload

    p = Parameter(key="k", type=ParamType.template, value="v")
    ppayload = p.to_api_payload()
    assert "list" not in ppayload
    assert "map" not in ppayload

    p2 = Parameter(key="k", type=ParamType.template)
    p2payload = p2.to_api_payload()
    assert "value" not in p2payload


def test_builtin_variable_rejects_display_name() -> None:
    with pytest.raises(ValidationError) as exc_info:
        BuiltInVariable(type="Page URL")
    msg = str(exc_info.value)
    assert "lowerCamelCase" in msg
    assert "pageUrl" in msg


def test_builtin_variable_accepts_camelcase() -> None:
    bv = BuiltInVariable(type="pageUrl")
    assert bv.type.value == "pageUrl"
    assert bv.to_api_payload() == {"type": "pageUrl"}


def test_yaml_none_values_dropped_at_root(tmp_path: Path) -> None:
    yaml_text = (
        "container:\n  account_id: 'auto'\n  container_id: 'GTM-Y'\ntags: null\nvariables: null\n"
    )
    p = tmp_path / "spec.yaml"
    p.write_text(yaml_text, encoding="utf-8")

    raw = yaml.safe_load(yaml_text)
    assert raw["tags"] is None

    spec = load_spec(p)
    assert spec.tags == []
    assert spec.variables == []


def test_variable_empty_type_rejected() -> None:
    with pytest.raises(ValidationError):
        Variable(name="x", type="")
