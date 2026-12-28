"""Reject unproven local AG routing decisions without contacting partners."""

import pytest

from tests.unit.modules.test_win_mssql_routing import api  # noqa: F401
from tests.unit.modules.test_win_mssql_routing import caps  # noqa: F401
from tests.unit.modules.test_win_mssql_routing import catalog  # noqa: F401
from tests.unit.modules.test_win_mssql_routing import record


@pytest.mark.parametrize("missing", [1, 2, 4, 5])
def test_truncated_result_never_proves_absence_or_match(api, caps, catalog, missing):
    # Dropping one tied target leaves a plausible, but different, routing list.
    partial = catalog[:missing] + catalog[missing + 1:] if missing < len(catalog) else []
    calls = record(api, [caps], partial, [caps], partial)
    result = api.info("SalesAG")
    assert result["result"] is False and "exists" not in result
    plan = api.plan("SalesAG", {"db_failover": True})
    assert plan["result"] is False and plan["changes"] == {}
    assert len(calls) == 4 and all(sql.startswith("SELECT ") for sql, _ in calls)


@pytest.mark.parametrize("patch", [
    {"result": False}, {"result": None}, {"exists": 1},
    {"properties": {"dtc_support": "NONE", "db_failover": True, "replicas": {}}},
    {"properties": {"db_failover": True}},
    {"properties": {"dtc_support": "NONE", "db_failover": True,
                    "replicas": {"SQL01": {"read_only_routing_list": []}}}},
    {"properties": {"dtc_support": "NONE", "db_failover": True, "replicas": None}},
])
def test_failed_or_partial_primary_never_matches(api, caps, catalog, monkeypatch, patch):
    record(api, [caps], catalog)
    observed = api.info("SalesAG")
    assert observed["result"] is True
    if "properties" in patch:
        observed["item"]["state"].update(patch)
        patch = {}
    monkeypatch.setattr(api, "info", lambda *_: {**observed, **patch})
    plan = api.plan("SalesAG", {"db_failover": True})
    assert plan["result"] is False and plan["changes"] == {}


@pytest.mark.parametrize("field,value", [
    ("group_id", " "), ("group_id", True), ("local_id", 1),
    ("local_id", " r1"), ("db_failover", 1.0), ("cluster_type", 0.0),
    ("is_contained", 0.0), ("dtc_support", 0.0),
])
def test_invalid_identity_or_flags_are_not_proof(api, caps, catalog, field, value):
    for row in catalog:
        row[field] = value
        if field == "local_id":
            for key in ("replica_id", "read_only_replica_id"):
                if row[key] == "r1":
                    row[key] = value
    record(api, [caps], catalog)
    assert api.info("SalesAG")["result"] is False


@pytest.mark.parametrize("replicas", [
    {"SQL01": {"read_only_routing_list": ["SQL01"], "primary_role_allow_connections": "READ_WRITE"}},
    {"SQL01": {"read_only_routing_list": [["SQL02", "SQL03"]]},
     "SQL03": {"secondary_role_allow_connections": "NO"}},
    {"SQL01": {"read_only_routing_list": []}, "sql01": {"read_only_routing_list": []}},
])
def test_contradictory_request_does_not_open_sql(api, replicas):
    plan = api.plan("SalesAG", {"replicas": replicas})
    assert plan["result"] is False and plan["changes"] == {}
    api.connect.assert_not_called()


@pytest.mark.parametrize("override", [
    {"hadr": 0, "server_name": None}, {"hadr": 0, "edition": None},
    {"hadr": 0.0}, {"major": 15.0}, {"engine": 3.0},
    {"metadata": 1.0}, {"server_state": 1.0},
])
def test_ambiguous_capabilities_stop_before_catalog(api, caps, catalog, override):
    calls = record(api, [{**caps, **override}], catalog)
    assert api.info("SalesAG")["result"] is False
    assert len(calls) == 1


def test_performance_permission_must_be_an_explicit_grant(api, caps, catalog):
    calls = record(api, [{**caps, "major": 16}], [{"performance_state": 1.0}], catalog)
    assert api.info("SalesAG")["result"] is False
    assert len(calls) == 2


@pytest.mark.parametrize("patch", [
    {"catalog_rows": None}, {"catalog_rows": False}, {"local_role": "PRIMARY"},
    {"read_only_replica_id": "r2"}, {"is_contained": 1},
])
def test_ambiguous_absence_is_not_reported_as_absent(api, caps, catalog, patch):
    row = dict.fromkeys(catalog[0])
    row.update(catalog_rows=0, is_contained=0)
    calls = record(api, [caps], [{**row, **patch}])
    result = api.info("SalesAG")
    assert result["result"] is False and "exists" not in result
    sql, params = calls[-1]
    assert "COUNT_BIG(g.group_id) OVER () AS catalog_rows" in sql
    assert "LEFT JOIN sys.availability_groups AS g ON g.name = ?" in sql
    assert params == ("SalesAG",)


def test_unmanaged_owner_and_fresh_readback(api, caps, catalog):
    # SQL02 also routes to SQL03. Removing just SQL01's dependency is not enough.
    catalog[3].update(routing_priority=1, read_only_replica_id="r3")
    request = {"replicas": {
        "SQL01": {"read_only_routing_list": []},
        "SQL03": {"secondary_role_allow_connections": "NO"},
    }}
    changed = [dict(catalog[i], catalog_rows=3, routing_priority=None, read_only_replica_id=None)
               for i in (0, 1, 3)]
    changed[0]["secondary_role_allow_connections"] = "NO"
    calls = record(api, [caps], catalog, [caps], catalog, [caps], changed)
    rejected = api.plan("SalesAG", request)
    assert rejected["result"] is False and rejected["changes"] == {}
    request["replicas"]["SQL02"] = {"read_only_routing_list": []}
    drift = api.plan("SalesAG", request)
    assert drift["status"] == "planned"
    assert drift["plan"]["replicas"]["SQL02"]["read_only_routing_list"] == {
        "old": [["SQL03"]], "new": [],
    }
    assert api.plan("SalesAG", request) == {"result": True, "status": "noop", "comment": "Routing policy matches", "changes": {}}
    assert len(calls) == 6 and all(sql.startswith("SELECT ") for sql, _ in calls)
