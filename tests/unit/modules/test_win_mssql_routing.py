"""Read-only AG routing contract against a recording local SQL connection."""

from copy import deepcopy
from unittest.mock import Mock

import pytest

from saltext.mssql.modules import win_mssql_routing_mod as module


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setattr(module, "__pillar__", {}, raising=False)
    monkeypatch.setattr(module, "connect", Mock())
    return module


@pytest.fixture
def caps():
    return dict(major=15, engine=3, edition="Developer Edition (64-bit)", hadr=1,
                metadata=1, server_state=1, server_name="SQL01", instance_name="MSSQLSERVER")


def record(api, *results):
    calls = []
    replies = iter(results)
    conn = api.connect.return_value

    def cursor():
        cur = Mock(rowcount=-1)

        def execute(sql, params):
            calls.append((sql, params))
            rows = next(replies)
            if isinstance(rows, Exception):
                raise rows
            cur.description = [(key,) for key in rows[0]] if rows else []
            cur.__iter__ = Mock(return_value=iter(tuple(row.values()) for row in rows))

        cur.execute.side_effect = execute
        return cur

    conn.cursor.side_effect = cursor
    return calls


def test_standalone_stops_at_capabilities(api, caps):
    caps.update(engine=2, edition="Standard Edition", hadr=0)
    calls = record(api, [caps])
    result = api.info(group="SalesAG")
    assert result == {"result": True, "exists": False, "item": None, "status": "disabled"}
    api.connect.assert_called_once_with("MSSQLSERVER", {}, 10, "master")
    api.connect.return_value.close.assert_called_once()
    assert len(calls) == 1 and "IsHadrEnabled" in calls[0][0]


@pytest.fixture
def catalog():
    def row(source, priority=None, target=None):
        return dict(catalog_rows=5, group_id="group-1", name="SalesAG", local_role="PRIMARY",
                    local_id="r1", basic_features=False, is_distributed=False,
                    is_contained=0, cluster_type=0, dtc_support=False, db_failover=True,
                    replica_id=f"r{source}", replica_server_name=f"SQL0{source}",
                    availability_mode="SYNCHRONOUS_COMMIT",
                    primary_role_allow_connections="ALL", secondary_role_allow_connections="READ_ONLY",
                    read_only_routing_url=f"TCP://SQL0{source}.example.org:1433",
                    routing_priority=priority, read_only_replica_id=target)

    return [row(3), row(1, 2, "r1"), row(1, 1, "r3"), row(2), row(1, 1, "r2")]


def test_inventory_groups_tied_priorities_and_preserves_fallback(api, caps, catalog):
    calls = record(api, [caps], catalog)
    result = api.info("SalesAG")
    assert result["result"] is True and result["exists"] is True
    assert result["item"]["state"]["local_role"] == "PRIMARY"
    current = result["item"]["state"]["properties"]
    assert current["dtc_support"] == "NONE" and current["db_failover"] is True
    assert list(current["replicas"]) == ["SQL01", "SQL02", "SQL03"]
    assert current["replicas"]["SQL01"] == {
        "primary_role_allow_connections": "ALL", "secondary_role_allow_connections": "READ_ONLY",
        "read_only_routing_url": "TCP://sql01.example.org:1433",
        "read_only_routing_list": [["SQL02", "SQL03"], ["SQL01"]],
    }
    assert current["replicas"]["SQL03"]["read_only_routing_list"] == []
    assert len(calls) == 2
    sql, params = calls[-1]
    assert params == ("SalesAG",) and "SalesAG" not in sql
    assert "sys.availability_read_only_routing_lists" in sql and "g.is_contained" not in sql


def absent(catalog, major=15):
    row = dict.fromkeys(catalog[0])
    row.update(catalog_rows=0, is_contained=0 if major < 16 else None)
    return [row]


def test_local_absence_is_distinct_from_failed_read(api, caps, catalog):
    caps.update(major=16)
    calls = record(api, [caps], [{"performance_state": 1}], absent(catalog, 16))
    result = api.info("SalesAG")
    assert result == {"result": True, "exists": False, "item": None, "status": "absent"}
    assert "g.is_contained" in calls[-1][0]
    record(api, [caps], [{"performance_state": 1}], PermissionError("secret-42"))
    failed = api.info("SalesAG")
    assert failed["result"] is False and "exists" not in failed and "secret-42" not in str(failed)


@pytest.mark.parametrize("override", [
    {"major": 13}, {"major": 18}, {"engine": 2}, {"edition": "Unknown"},
    {"hadr": None}, {"metadata": 0}, {"server_state": 0}, {"instance_name": "OTHER"},
    {"server_name": "SQL02"},
])
def test_unsupported_or_inconsistent_server(api, caps, catalog, override):
    caps.update(override)
    record(api, [caps], catalog)
    assert api.info("SalesAG")["result"] is False


def test_permission_gate_on_2022(api, caps, catalog):
    caps.update(major=16)
    calls = record(api, [caps], [{"performance_state": 0}], catalog)
    assert api.info("SalesAG")["result"] is False
    assert len(calls) == 2 and "VIEW SERVER PERFORMANCE STATE" in calls[1][0]


@pytest.mark.parametrize("field,value", [
    ("is_contained", 1), ("is_distributed", 1), ("cluster_type", 2), ("basic_features", 1),
    ("basic_features", None), ("dtc_support", None), ("db_failover", "0"),
    ("local_role", "RESOLVING"), ("local_id", None), ("name", "OtherAG"),
    ("availability_mode", "CONFIGURATION_ONLY"), ("primary_role_allow_connections", None),
    ("secondary_role_allow_connections", "UNKNOWN"), ("read_only_routing_url", "tcp://secret@sql:42"),
])
def test_unknown_or_unsupported_inventory(api, caps, catalog, field, value):
    for row in catalog:
        row[field] = value
    record(api, [caps], catalog)
    result = api.info("SalesAG")
    assert result["result"] is False and "secret" not in str(result)


@pytest.mark.parametrize("index,override", [
    (0, {"group_id": "other"}), (0, {"replica_server_name": "sql02"}), (0, {"replica_id": None}),
    (0, {"read_only_replica_id": "r2"}), (1, {"read_only_replica_id": "r2"}),
    (1, {"routing_priority": 0}), (1, {"routing_priority": 3}), (1, {"read_only_replica_id": "r9"}),
    (1, {"replica_server_name": "SQLX"}), (1, {"primary_role_allow_connections": "READ_WRITE"}),
])
def test_inconsistent_rows_do_not_produce_partial_routes(api, caps, catalog, index, override):
    catalog[index].update(override)
    record(api, [caps], catalog)
    assert api.info("SalesAG")["result"] is False


@pytest.mark.parametrize("group", [None, "", "AG ", "x" * 129, "AG\x00"])
def test_invalid_group_never_connects(api, group):
    assert api.info(group)["result"] is False
    api.connect.assert_not_called()


def test_read_only_plan_is_deterministic_and_does_not_change_arguments(api, caps, catalog):
    wanted = {"replicas": {
        "SQL03": {"read_only_routing_url": "tcp://NEW.example.org:1500"},
        "SQL01": {"read_only_routing_list": ["SQL03", "SQL02"],
                  "primary_role_allow_connections": "read_write"},
        "SQL02": {"secondary_role_allow_connections": "all"},
    }, "dtc_support": "per_db", "db_failover": False}
    original = deepcopy(wanted)
    calls = record(api, [caps], catalog, [caps], list(reversed(catalog)))
    result = api.plan("SalesAG", wanted)
    assert result == {
        "result": True, "status": "planned", "comment": "Routing policy differs", "changes": {},
        "plan": {
            "dtc_support": {"old": "NONE", "new": "PER_DB"},
            "db_failover": {"old": True, "new": False},
            "replicas": {
                "SQL01": {
                    "primary_role_allow_connections": {"old": "ALL", "new": "READ_WRITE"},
                    "read_only_routing_list": {"old": [["SQL02", "SQL03"], ["SQL01"]],
                                               "new": [["SQL03"], ["SQL02"]]},
                },
                "SQL02": {"secondary_role_allow_connections": {"old": "READ_ONLY", "new": "ALL"}},
                "SQL03": {"read_only_routing_url": {"old": "TCP://sql03.example.org:1433",
                                                    "new": "TCP://new.example.org:1500"}},
            },
        },
    }
    assert repr(api.plan("SalesAG", wanted)) == repr(result)
    assert wanted == original
    assert len(calls) == 4
    for sql, _ in calls:
        assert sql.startswith("SELECT ")
        assert not any(token in sql.upper() for token in (";", "EXEC ", "ALTER AVAILABILITY", "DM_HADR_CLUSTER", "OPENQUERY"))


def test_matching_policies_ignore_tie_order_and_unmanaged_fields(api, caps, catalog):
    record(api, [caps], catalog)
    desired = {"db_failover": True, "replicas": {
        "SQL01": {"read_only_routing_list": [["SQL03", "SQL02"], "SQL01"]},
        "SQL02": {"read_only_routing_url": "tcp://sql02.example.org:1433"},
    }}
    assert api.plan("SalesAG", desired) == {"result": True, "status": "noop", "comment": "Routing policy matches", "changes": {}}


@pytest.mark.parametrize("bad", [
    {}, None, [], {"replicas": {}}, {"replicas": None}, {"replicas": {"SQL01": {}}},
    {"db_failover": 1}, {"db_failover": "False"}, {"db_failover": None},
    {"dtc_support": "ON"}, {"confirm": True}, {"replicas": {"SQL02": {"secret-42": True}}},
    *({"replicas": {"SQL01": {"read_only_routing_list": value}}} for value in (
        "SQL02", None, [[]], [None], [["SQL02", "SQL02"]], ["SQL02", ["sql02"]], [[["SQL02"]]],
    )),
    *({"replicas": {"SQL02": {"read_only_routing_url": url}}} for url in (
        None, "NONE", "TCP://host:0", "TCP://host:65536", "TCP://user:secret-42@host:1433",
        "TCP://host:1433/", "tcp://host:1433;secret-42", "http://host:1433",
    )),
    {"replicas": {"SQL02": {"primary_role_allow_connections": "READ_ONLY"}}},
    {"replicas": {"SQL02": {"secondary_role_allow_connections": "READ_WRITE"}}},
])
def test_invalid_properties_fail_closed_before_connect(api, bad):
    result = api.plan("SalesAG", bad)
    assert result["result"] is False and result["changes"] == {} and "secret-42" not in str(result)
    api.connect.assert_not_called()


@pytest.mark.parametrize("replicas", [
    {"SQL01": {"read_only_routing_list": ["SQL09"]}},
    {"SQL09": {"primary_role_allow_connections": "ALL"}},
    {"SQL02": {"secondary_role_allow_connections": "NO"}},
    {"SQL01": {"primary_role_allow_connections": "READ_WRITE"}},
])
def test_reject_inconsistent_effective_topology(api, caps, catalog, replicas):
    record(api, [caps], catalog)
    result = api.plan("SalesAG", {"db_failover": False, "replicas": replicas})
    assert result["result"] is False and result["changes"] == {}


def test_validate_routes_after_merging_all_requested_options(api, caps, catalog):
    catalog[0]["read_only_routing_url"] = None
    calls = record(api, [caps], catalog, [caps], catalog, [caps], catalog)
    assert api.plan("SalesAG", {"dtc_support": "NONE"})["result"] is False
    fix = {"replicas": {"SQL03": {"read_only_routing_url": "TCP://sql03:1433"}}}
    assert api.plan("SalesAG", fix)["status"] == "planned"
    clear = {"replicas": {"SQL01": {"read_only_routing_list": []},
                          "SQL02": {"secondary_role_allow_connections": "NO"}}}
    result = api.plan("SalesAG", clear)
    assert result["plan"]["replicas"]["SQL01"]["read_only_routing_list"]["new"] == []
    assert len(calls) == 6


def test_nonprimary_absent_disabled_and_failed_inventory_are_not_noops(api, caps, catalog):
    for row in catalog:
        row["local_role"] = "SECONDARY"
    record(api, [caps], catalog, [caps], catalog, [caps], absent(catalog), [{**caps, "hadr": 0}],
           RuntimeError("secret-42"))
    assert api.info("SalesAG")["item"]["state"]["local_role"] == "SECONDARY"
    for _ in range(4):
        result = api.plan("SalesAG", {"db_failover": True})
        assert result["result"] is False and result["changes"] == {} and "secret-42" not in str(result)


def test_loader_names_and_examples(api, monkeypatch):
    monkeypatch.setattr(api, "is_windows", lambda: False)
    assert api.__virtual__()[0] is False
    monkeypatch.setattr(api, "is_windows", lambda: True)
    assert api.__virtual__() == "win_mssql_routing"
    for function in (api.info, api.plan):
        assert ".. code-block:: bash" in function.__doc__
        assert f"salt-call --local win_mssql_routing.{function.__name__} group=" in function.__doc__


@pytest.mark.parametrize("major", [14, 17])
def test_bound_group_named_instance_and_granted_access(api, caps, catalog, major):
    group = "Sales'AG"
    caps.update(major=major, instance_name="ERP", server_name=r"SQL01\ERP")
    for row in catalog:
        row["name"] = group
        if row["replica_id"] == "r1":
            row["replica_server_name"] = caps["server_name"]
    replies = [[{"performance_state": 1}]] if major >= 16 else []
    calls = record(api, [caps], *replies, catalog)
    assert api.plan(group, {"dtc_support": "NONE"}, instance_name="ERP")["status"] == "noop"
    api.connect.assert_called_once_with("ERP", {}, 10, "master")
    assert calls[-1][1] == (group,) and group not in calls[-1][0]


def test_conflicting_availability_modes_within_one_replica(api, caps, catalog):
    catalog[1]["availability_mode"] = "ASYNCHRONOUS_COMMIT"
    record(api, [caps], catalog)
    assert api.info("SalesAG")["result"] is False


def test_routing_settings(api, caps, catalog):
    for row in catalog:
        row.update(routing_priority=None, read_only_replica_id=None)
        if row["replica_id"] == "r3":
            row["read_only_routing_url"] = None
    unique = list({row["replica_id"]: dict(row, catalog_rows=3) for row in catalog}.values())
    record(api, [caps], unique, [caps], unique)
    snapshot = api.info("SalesAG")
    settings = snapshot["item"]["settings"]
    assert "read_only_routing_url" not in settings["replicas"]["SQL03"]
    assert api.plan("SalesAG", settings)["status"] == "noop"
