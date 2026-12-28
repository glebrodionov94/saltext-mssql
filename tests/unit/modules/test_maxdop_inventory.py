"""Offline MAXDOP inventory through the sizing execution provider."""

import json
from unittest.mock import Mock

import pytest

from saltext.mssql.modules import win_mssql_sizing_mod as sizing


@pytest.fixture
def inventory(monkeypatch):
    from saltext.mssql.modules import win_mssql_maxdop_mod as inventory_mod

    monkeypatch.setattr(inventory_mod, "__salt__", {}, raising=False)
    return inventory_mod


@pytest.fixture
def snapshot(inventory, monkeypatch):
    host = {
        "machine": "LAB",
        "instance_name": "REPORTS",
        "major_version": 15,
        "edition": "Standard Edition",
        "is_clustered": 0,
        "cpu_count": 12,
        "scheduler_count": 12,
        "online_node_count": 2,
        "affinity_type_desc": "MANUAL",
        "max_workers_count": 512,
        "stack_size_in_bytes": 2097152,
        "physical_memory_mb": 8192,
    }
    nodes = [{"node_id": i, "schedulers": 5, "online_scheduler_count": 5} for i in range(2)]
    keys = ("name", "value", "value_in_use", "minimum", "maximum")
    options = [
        dict(zip(keys, row))
        for row in (
            ("max degree of parallelism", 0, 4, 0, 32767),
            ("min server memory (MB)", 0, 16, 0, 2147483647),
            ("max server memory (MB)", 4096, 4096, 128, 2147483647),
        )
    ]
    query = Mock(side_effect=[{"rows": rows} for rows in ([host], nodes, options)])
    monkeypatch.setattr(sizing, "__pillar__", {}, raising=False)
    monkeypatch.setattr(sizing, "connect", Mock())
    monkeypatch.setattr(sizing, "_local_machine", lambda: "LAB")
    monkeypatch.setattr(sizing, "execute_query", query)
    provider = Mock(wraps=sizing.plan)
    inventory.__salt__["win_mssql_sizing.plan"] = provider
    return provider, query, nodes


def test_one_read_only_snapshot(inventory, snapshot):
    provider, query, nodes = snapshot
    result = inventory.info(instance_name="reports")
    provider.assert_called_once_with(instance_name="reports")
    assert query.call_count == 3
    assert all(call.args[1].strip().startswith("SELECT") for call in query.call_args_list)
    assert json.loads(json.dumps(result)) == {
        "result": True,
        "exists": True,
        "item": {"id": {}, "scope": {"instance_name": "REPORTS"}, "settings": {},
                 "state": {"configured_maxdop": 0, "active_maxdop": 4, "cpu_count": 12,
                           "scheduler_count": 12, "online_schedulers": 10, "online_node_count": 2,
                           "affinity_type_desc": "MANUAL", "nodes": nodes},
                 "computed": {"recommended_maxdop": 5}},
    }


@pytest.mark.parametrize("fault", ["missing", "wrong", "legacy", "other", "failed", "nodes"])
def test_rejects_unverified_advice(inventory, snapshot, fault):
    provider, _, _ = snapshot
    plan = provider(instance_name="REPORTS")
    if fault == "missing":
        plan["recommended"].pop("maxdop")
    elif fault == "wrong":
        plan["recommended"]["maxdop"] = 4
    elif fault == "legacy":
        plan["evidence"]["major_version"] = 14
    elif fault == "other":
        plan["instance_name"] = "OTHER"
    elif fault == "failed":
        plan.update(result=False, error="sensitive")
    else:
        plan["evidence"]["nodes"].clear()
    provider.return_value = plan
    result = inventory.info("REPORTS")
    assert result["result"] is False
    assert result["recommended_maxdop"] is None
    assert "sensitive" not in json.dumps(result)


def test_provider_error_is_sanitized(inventory):
    provider = Mock(side_effect=RuntimeError("sensitive"))
    inventory.__salt__["win_mssql_sizing.plan"] = provider
    result = inventory.info()
    provider.assert_called_once_with(instance_name="MSSQLSERVER")
    assert result["result"] is False
    assert result["recommended_maxdop"] is None
    assert "sensitive" not in json.dumps(result)
    assert "permissions" in result["error"]
