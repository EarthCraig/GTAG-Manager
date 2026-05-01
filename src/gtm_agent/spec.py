from __future__ import annotations

from enum import Enum
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class ParamType(str, Enum):
    template = "template"
    boolean = "boolean"
    integer = "integer"
    list = "list"
    map = "map"
    tagReference = "tagReference"
    triggerReference = "triggerReference"


class BuiltInVariableType(str, Enum):
    pageUrl = "pageUrl"
    pageHostname = "pageHostname"
    pagePath = "pagePath"
    referrer = "referrer"
    event = "event"
    clickElement = "clickElement"
    clickClasses = "clickClasses"
    clickId = "clickId"
    clickTarget = "clickTarget"
    clickUrl = "clickUrl"
    clickText = "clickText"
    formElement = "formElement"
    formClasses = "formClasses"
    formId = "formId"
    formTarget = "formTarget"
    formUrl = "formUrl"
    formText = "formText"
    errorMessage = "errorMessage"
    errorUrl = "errorUrl"
    errorLine = "errorLine"
    historySource = "historySource"
    newHistoryFragment = "newHistoryFragment"
    oldHistoryFragment = "oldHistoryFragment"
    newHistoryState = "newHistoryState"
    oldHistoryState = "oldHistoryState"
    historyChangeSource = "historyChangeSource"
    scrollDepthThreshold = "scrollDepthThreshold"
    scrollDepthUnits = "scrollDepthUnits"
    scrollDepthDirection = "scrollDepthDirection"
    videoProvider = "videoProvider"
    videoUrl = "videoUrl"
    videoTitle = "videoTitle"
    videoDuration = "videoDuration"
    videoCurrentTime = "videoCurrentTime"
    videoVisible = "videoVisible"
    videoStatus = "videoStatus"
    videoPercent = "videoPercent"
    randomNumber = "randomNumber"
    htmlId = "htmlId"


VariableType = str
TriggerType = str
TagType = str


class Parameter(BaseModel):
    """GTM API parameter. Recursive: list/map children are themselves Parameters.

    Python attribute names are ``list_children`` / ``map_children`` to avoid
    shadowing builtins during forward-ref evaluation (Python 3.14 + Pydantic
    v2 looks up names from the class namespace and a field literally named
    ``list`` defaults to ``None``, breaking ``list[Parameter]`` evaluation).
    The YAML/API field names remain ``list`` / ``map`` via Pydantic aliases.
    """

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    key: str
    type: ParamType
    value: str | None = None
    list_children: list[Parameter] | None = Field(default=None, alias="list")
    map_children: list[Parameter] | None = Field(default=None, alias="map")

    def to_api_payload(self) -> dict[str, Any]:
        out: dict[str, Any] = {"key": self.key, "type": self.type.value}
        if self.value is not None:
            out["value"] = self.value
        if self.list_children is not None:
            out["list"] = [p.to_api_payload() for p in self.list_children]
        if self.map_children is not None:
            out["map"] = [p.to_api_payload() for p in self.map_children]
        return out


class Condition(BaseModel):
    """A single match condition used inside trigger ``customEventFilter``/``filter``."""

    model_config = ConfigDict(extra="forbid")

    type: str
    parameter: list[Parameter]

    def to_api_payload(self) -> dict[str, Any]:
        return {
            "type": self.type,
            "parameter": [p.to_api_payload() for p in self.parameter],
        }


class Container(BaseModel):
    model_config = ConfigDict(extra="forbid")

    account_id: str
    container_id: str
    workspace_id: str = "auto"


class Variable(BaseModel):
    """A user-defined variable.

    ``type`` is intentionally a permissive ``str`` rather than a closed enum —
    GTM exposes too many variable types to enumerate exhaustively and new ones
    appear with platform updates. Common values:

    - ``v``    data layer variable
    - ``c``    constant
    - ``jsm``  custom JavaScript
    - ``gas``  Google Analytics settings
    - ``k``    first-party cookie
    - ``r``    random number
    - ``u``    URL
    - ``smm``  lookup table
    """

    model_config = ConfigDict(extra="forbid")

    name: str
    type: VariableType
    parameter: list[Parameter] = Field(default_factory=list)

    @field_validator("type")
    @classmethod
    def _type_non_empty(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("Variable.type must be a non-empty string")
        return v

    def to_api_payload(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "type": self.type,
            "parameter": [p.to_api_payload() for p in self.parameter],
        }


class Trigger(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    type: TriggerType
    custom_event_filter: list[Condition] | None = None
    filter: list[Condition] | None = None
    parameter: list[Parameter] | None = None

    @field_validator("type")
    @classmethod
    def _type_non_empty(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("Trigger.type must be a non-empty string")
        return v

    def to_api_payload(self) -> dict[str, Any]:
        out: dict[str, Any] = {"name": self.name, "type": self.type}
        if self.custom_event_filter is not None:
            out["customEventFilter"] = [c.to_api_payload() for c in self.custom_event_filter]
        if self.filter is not None:
            out["filter"] = [c.to_api_payload() for c in self.filter]
        if self.parameter is not None:
            out["parameter"] = [p.to_api_payload() for p in self.parameter]
        return out


class Tag(BaseModel):
    """A tag.

    ``firing_trigger_id`` and ``blocking_trigger_id`` hold trigger **names** at
    spec time. The applier resolves names to GTM IDs at submit time; this model
    intentionally does not perform that resolution.
    """

    model_config = ConfigDict(extra="forbid")

    name: str
    type: TagType
    parameter: list[Parameter] = Field(default_factory=list)
    firing_trigger_id: list[str] = Field(default_factory=list)
    blocking_trigger_id: list[str] | None = None
    tag_firing_option: str | None = None
    paused: bool | None = None
    live_only: bool | None = None

    @field_validator("type")
    @classmethod
    def _type_non_empty(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("Tag.type must be a non-empty string")
        return v

    def to_api_payload(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "name": self.name,
            "type": self.type,
            "parameter": [p.to_api_payload() for p in self.parameter],
            "firingTriggerId": list(self.firing_trigger_id),
        }
        if self.blocking_trigger_id is not None:
            out["blockingTriggerId"] = list(self.blocking_trigger_id)
        if self.tag_firing_option is not None:
            out["tagFiringOption"] = self.tag_firing_option
        if self.paused is not None:
            out["paused"] = self.paused
        if self.live_only is not None:
            out["liveOnly"] = self.live_only
        return out


class BuiltInVariable(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: BuiltInVariableType

    @field_validator("type", mode="before")
    @classmethod
    def _reject_display_name(cls, v: Any) -> Any:
        if isinstance(v, str) and " " in v:
            raise ValueError(
                f"BuiltInVariable.type must be lowerCamelCase like 'pageUrl', "
                f"not display name {v!r}"
            )
        return v

    def to_api_payload(self) -> dict[str, Any]:
        return {"type": self.type.value}


class Spec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    container: Container
    built_in_variables: list[BuiltInVariable] = Field(default_factory=list)
    variables: list[Variable] = Field(default_factory=list)
    triggers: list[Trigger] = Field(default_factory=list)
    tags: list[Tag] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _drop_none_at_root(cls, data: Any) -> Any:
        if isinstance(data, dict):
            return {k: v for k, v in data.items() if v is not None}
        return data


Parameter.model_rebuild()


def load_spec(path: Path) -> Spec:
    """Load and validate a YAML spec file. Raises ``pydantic.ValidationError`` on bad input."""
    with Path(path).open("r", encoding="utf-8") as f:
        raw = yaml.safe_load(f)
    if raw is None:
        raw = {}
    return Spec.model_validate(raw)
