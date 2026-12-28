"""Offline SQL Agent alert inventory contract."""

import json
from unittest.mock import Mock

import pytest

from saltext.mssql.modules import win_mssql_agent_mod as agent


@pytest.fixture
def provider(monkeypatch):
    connect = Mock()
    query = Mock()
    monkeypatch.setattr(agent, "__pillar__", {}, raising=False)
    monkeypatch.setattr(agent, "connect", connect)
    monkeypatch.setattr(agent, "execute_query", query)
    return connect, query


CAPS = {"rows": [{"major": 15, "engine": 2, "agent_xps": 0}]}


@pytest.mark.parametrize("count", [0, 1, 100])
def test_bulk_alerts(provider, count):
    connect, query = provider
    expected = [
        {"name": f"Alert {n:03}", "message_id": 825 if n % 2 else 0,
         "severity": 0 if n % 2 else 17, "enabled": bool(n % 2)}
        for n in range(count)
    ]
    rows = [dict(row, command="private", notification_message="private") for row in expected]
    query.side_effect = [CAPS, {"rows": rows}]
    for row in expected:
        key = "severity" if row["severity"] else "message_id"
        name = row.pop("name")
        settings = {key: row[key], "enabled": row["enabled"]}
        row_copy = row.copy()
        row.clear()
        row.update(id=dict(name=name), scope=dict(instance_name="MSSQLSERVER"),
                   settings=settings, state=row_copy)
    result = agent.alert_list()
    assert json.loads(json.dumps(result)) == {"result": True, "items": expected}
    connect.assert_called_once_with("MSSQLSERVER", {}, 10, "msdb")
    connect.return_value.close.assert_called_once_with()
    assert query.call_count == 2
    for call in query.call_args_list:
        assert call.args[1].strip().startswith("SELECT")
    sql = " ".join(query.call_args.args[1].lower().split())
    assert "from dbo.sysalerts order by name, id" in sql
    assert "isnull(message_id, 0)" in sql and "isnull(severity, 0)" in sql
    assert "cast(enabled as bit)" in sql
    assert not any(token in sql for token in ("*", "command", "notification_message", "event_description"))


def test_matches_alert_info_for_non_message_alert(provider):
    connect, query = provider
    row = {"name": "Counter", "message_id": 0, "severity": 0, "enabled": False}
    query.side_effect = [CAPS, {"rows": [row]}, CAPS, {"rows": [row]}]
    result = agent.alert_list("LAB")
    connect.assert_called_once_with("LAB", {}, 10, "msdb")
    info = agent.alert_info("Counter", "LAB")
    assert result["items"] == [info["item"]]
    queries = [" ".join(call.args[1].split()).partition(" FROM")[0] for call in query.call_args_list]
    assert queries[1] == queries[3]


@pytest.mark.parametrize("instance", [None, " ", "x" * 17, "x\x00y"])
def test_invalid_instance(provider, instance):
    connect, _ = provider
    assert agent.alert_list(instance)["result"] is False
    connect.assert_not_called()


@pytest.mark.parametrize("failure", ["connect", "unsupported", "denied", "row", "close"])
def test_no_partial_inventory_or_driver_diagnostics(provider, failure):
    connect, query = provider
    error = PermissionError("private command")
    query.side_effect = [CAPS, {"rows": []}]
    if failure == "connect":
        connect.side_effect = error
    elif failure == "unsupported":
        query.side_effect = [{"rows": [{"major": 16, "engine": 4}]}]
    elif failure == "denied":
        query.side_effect = [CAPS, error]
    elif failure == "row":
        query.side_effect = [CAPS, {"rows": [{"name": "private"}]}]
    else:
        connect.return_value.close.side_effect = error
    result = agent.alert_list()
    assert result["result"] is False and result["error"]
    assert "items" not in result and "private" not in json.dumps(result)
    if failure != "connect":
        connect.return_value.close.assert_called_once_with()
    if failure == "unsupported":
        assert query.call_count == 1