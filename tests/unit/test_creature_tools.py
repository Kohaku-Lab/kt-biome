"""Scheduling tools in the shipped creature configurations."""

from pathlib import Path

import pytest
import yaml

from kohakuterrarium.bootstrap.tools import create_tool
from kohakuterrarium.core.config.types import ToolConfigItem

ROOT = Path(__file__).resolve().parents[2]

SCHEDULING = {
    "add_timer": "trigger",
    "add_schedule": "trigger",
    "delete_trigger": "builtin",
}


def _tools(name):
    data = yaml.safe_load(
        (ROOT / f"creatures/{name}/config.yaml").read_text(encoding="utf-8")
    )
    return data


def test_general_can_schedule_and_remove_its_own_wakeups():
    entries = {entry["name"]: entry for entry in _tools("general")["tools"]}
    for name, kind in SCHEDULING.items():
        assert entries[name]["type"] == kind
        tool = create_tool(ToolConfigItem(**entries[name]), loader=None, strict=True)
        assert tool.tool_name == name


@pytest.mark.parametrize("name", ["swe", "researcher"])
def test_specialist_creatures_inherit_scheduling_tools(name):
    data = _tools(name)
    assert data["base_config"] == "@kt-biome/creatures/general"
    assert "tools" not in data.get("no_inherit", [])
