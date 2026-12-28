"""Offline SQL Agent operator inventory contracts."""

import json
from unittest.mock import Mock

import pytest

from saltext.mssql.modules import win_mssql_agent_mod as agent


@pytest.fixture
def inventory(monkeypatch):
    connect = Mock()
    query = Mock()
    monkeypatch.setattr(agent, "__pillar__", {}, raising=False)
    monkeypatch.setattr(agent, "connect", connect)
    monkeypatch.setattr(agent, "execute_query", query)
    return connect, query


CAPS = {"rows": [{"major": 16, "engine": 3, "agent_xps": 0}]}


@pytest.mark.parametrize("count", [0, 1, 120])
def test_bulk_operator_projection(inventory, count):
    connect, query = inventory
    rows = [
        {"name": f"DBA{i:03}", "email_address": None if i else "ops@example.org", "enabled": not i}
        for i in range(count)
    ]
    query.side_effect = [CAPS, {"rows": rows}]
    result = agent.operator_list("OPS")
    assert json.loads(json.dumps(result)) == {"result": True, "items": [
        dict(id=dict(name=row["name"]), scope=dict(instance_name="OPS"),
             settings={k: v for k, v in row.items() if k != "name" and v is not None},
             state=dict(email_address=row["email_address"], enabled=row["enabled"])) for row in rows]}
    connect.assert_called_once_with("OPS", {}, 10, "msdb")
    connect.return_value.close.assert_called_once_with()
    connect.return_value.cursor.assert_not_called()
    assert query.call_count == 2
    for call in query.call_args_list:
        assert call.args[1].strip().upper().startswith("SELECT ")
    sql = " ".join(query.call_args.args[1].lower().split())
    assert sql == (
        "select name, email_address, cast(enabled as bit) as enabled "
        "from dbo.sysoperators order by name, id"
    )


@pytest.mark.parametrize("stage", ["connect", "unsupported", "select", "close"])
def test_failure_never_reports_empty_or_driver_details(inventory, stage):
    connect, query = inventory
    failure = PermissionError("private driver text")
    query.side_effect = [CAPS, {"rows": []}]
    if stage == "connect":
        connect.side_effect = failure
    elif stage == "unsupported":
        query.side_effect = [{"rows": [{"major": 16, "engine": 4}]}]
    elif stage == "select":
        query.side_effect = [CAPS, failure]
    else:
        connect.return_value.close.side_effect = failure
    result = agent.operator_list()
    assert result["result"] is False
    assert "items" not in result
    assert "private" not in json.dumps(result)
    assert "SELECT" in result["error"]
    connect.assert_called_once_with("MSSQLSERVER", {}, 10, "msdb")
    assert query.call_count == {"connect": 0, "unsupported": 1, "select": 2, "close": 2}[stage]


@pytest.mark.parametrize("instance", [None, " ", "bad\x00name", "X" * 17])
def test_invalid_instance_never_connects(inventory, instance):
    connect, query = inventory
    assert agent.operator_list(instance) == {"result": False, "error": "Invalid instance_name"}
    connect.assert_not_called()
    query.assert_not_called()


def test_projection_matches_operator_info(inventory):
    _, query = inventory
    row = {"name": "Support", "email_address": None, "enabled": False}
    query.side_effect = [CAPS, {"rows": [row]}, CAPS, {"rows": [row]}]
    assert agent.operator_list()["items"] == [agent.operator_info("Support")["item"]]
    bulk, single = (call.args[1].split("FROM")[0] for call in query.call_args_list[1::2])
    assert bulk.split() == single.split()