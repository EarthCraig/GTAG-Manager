from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from gtm_agent.client import GTMClient
from gtm_agent.spec import Spec, load_spec

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def mock_client() -> MagicMock:
    client = MagicMock(spec=GTMClient)
    client.list_accounts.return_value = []
    client.list_containers.return_value = []
    client.list_workspaces.return_value = []
    client.list_built_in_variables.return_value = []
    client.list_variables.return_value = []
    client.list_triggers.return_value = []
    client.list_tags.return_value = []
    return client


@pytest.fixture
def sample_spec_basic() -> Spec:
    return load_spec(FIXTURES / "spec_ga4_basic.yaml")


@pytest.fixture
def empty_state() -> dict:
    with (FIXTURES / "workspace_state_empty.json").open("r", encoding="utf-8") as f:
        return json.load(f)


@pytest.fixture
def partial_state() -> dict:
    with (FIXTURES / "workspace_state_partial.json").open("r", encoding="utf-8") as f:
        return json.load(f)
