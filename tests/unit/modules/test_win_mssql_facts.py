"""Read-only SQL facts at the Salt execution boundary."""

from importlib.util import find_spec
from unittest.mock import Mock

import pytest


def test_local_loader(monkeypatch):
    assert find_spec("saltext.mssql.modules.win_mssql_facts_mod"), "missing facts execution module"
    from saltext.mssql.modules import win_mssql_facts_mod as facts

    monkeypatch.setattr(facts, "is_windows", lambda: True)
    assert facts.__virtual__() == "win_mssql_facts"
    monkeypatch.setattr(facts, "is_windows", lambda: False)
    assert facts.__virtual__()[0] is False


@pytest.fixture
def facts(monkeypatch):
    from saltext.mssql.modules import win_mssql_facts_mod

    monkeypatch.setattr(win_mssql_facts_mod, "__pillar__", {}, raising=False)
    monkeypatch.setattr(win_mssql_facts_mod, "connect", Mock())
    return win_mssql_facts_mod


@pytest.mark.parametrize(
    "function,sql_type,suffix,zone",
    [
        ("SYSDATETIME", "datetime2(7)", ".0000001", "local"),
        ("SYSDATETIMEOFFSET", "datetimeoffset(7)", ".1234567-04:30", "offset"),
        ("SYSUTCDATETIME", "datetime2(7)", ".8765432", "utc"),
        ("GETDATE", "datetime", "", "local"),
        ("GETUTCDATE", "datetime", ".123", "utc"),
    ],
)
def test_clock(facts, function, sql_type, suffix, zone):
    conn = facts.connect.return_value
    cursor = Mock()
    conn.cursor.side_effect = lambda: cursor if conn.timeout == 30 else None
    stamp = "2026-03-01T04:05:06" + suffix
    cursor.fetchone.return_value = (stamp,)
    result = facts.clock(instance_name="X", function=function.lower(), statement_timeout=30)
    assert result == {
        "result": True,
        "instance_name": "X",
        "function": function,
        "sql_type": sql_type,
        "zone": zone,
        "value": stamp + ("Z" if zone == "utc" else ""),
    }
    facts.connect.assert_called_once_with("X", {}, 5, "master")
    cursor.execute.assert_called_once_with(f"SELECT CONVERT(varchar(40), {function}(), 126)")
    cursor.close.assert_called_once_with()
    conn.close.assert_called_once_with()


@pytest.mark.parametrize("function,timeout", [("GETDATE();--", 5), ([], 1), ("getdate", True),
                                               ("getdate", 0), ("getdate", 1.1)])
def test_clock_rejects_before_connect(facts, function, timeout):
    assert not facts.clock(function=function, statement_timeout=timeout)["result"]
    facts.connect.assert_not_called()


@pytest.mark.parametrize("bad", [None, (None,), ("secret",), ("2026-02-30T00:00:00",),
                                 ("2026-01-01T00:00:00+00:00",), RuntimeError("secret")])
def test_bad_clock_read(facts, bad, caplog):
    cursor = facts.connect.return_value.cursor.return_value
    cursor.fetchone.side_effect = [bad]
    result = facts.clock()
    assert result == {"result": False, "error": "SQL clock unavailable"}
    assert "secret" not in caplog.text


@pytest.mark.parametrize(
    "major,edition,code,allowed",
    [
        (14, "Standard", 2, "agent basic_ag backup_compression"),
        (14, "Enterprise", 3, "agent availability_groups backup_compression tde"),
        (15, "Standard", 2, "agent basic_ag backup_compression tde"),
        (16, "Web", 2, "agent s3_backup"),
        (16, "Express", 4, ""),
        (16, "Developer", 3, "agent availability_groups backup_compression tde s3_backup"),
        (17, "Standard Developer", 2, "agent basic_ag backup_compression tde s3_backup"),
        (17, "Enterprise Evaluation", 3, "agent availability_groups backup_compression tde s3_backup"),
    ],
)
def test_feature_matrix(facts, major, edition, code, allowed):
    cursor = facts.connect.return_value.cursor.return_value
    version = f"{major}.0.2000.5"
    cursor.fetchone.return_value = (version, f"{edition} Edition (64-bit)", code)
    report = facts.features()
    assert report["result"] and report["product_version"] == version
    assert report["major_version"] == major
    assert report["source"] == "server"
    gates = report["features"]
    assert {k for k, v in gates.items() if v["supported"]} == set(allowed.split())
    assert all(v["reason"] for v in gates.values() if not v["supported"])
    flags = report["setup_flags"]
    assert not flags["RS"] and not flags["SSMS"]
    assert flags["PolyBaseJava"] == (major == 15)
    assert flags["SQL_INST_JAVA"] == (major >= 15)
    assert flags["SQL_INST_MR"] == (major < 16)
    assert flags["MDS"] == (major < 17)
    cursor.execute.assert_called_once()
    assert cursor.execute.call_args.args[0].startswith("SELECT ")


@pytest.mark.parametrize(
    "row",
    [
        ("16.bad", "Enterprise", 3),
        ("18.0.1000.5", "Standard", 2),
        ("16.0.1000.5", "Nonstandard", 2),
        ("16.0.1000.5", "Standard", 4),
        ("16.0.1000.5", "Express", None),
        ("17.0.1000.5", "Web", 2),
        RuntimeError("secret"),
    ],
)
def test_unknown_features_fail_closed(facts, row, caplog):
    facts.connect.return_value.cursor.return_value.fetchone.side_effect = [row]
    result = facts.features()
    assert result == {"result": False, "error": "SQL version or edition unavailable or unsupported"}
    assert "secret" not in caplog.text


@pytest.mark.parametrize("count", [0, 1, 2])
def test_registry_requires_unique_local_match(facts, monkeypatch, count):
    from saltext.mssql.utils import _discovery

    row = dict(name="LAB", product_version="15.0.2000.5", edition="Standard Edition")
    snapshot = Mock(return_value={"instances": [row] * count})
    monkeypatch.setattr(_discovery, "cached_snapshot", snapshot)
    report = facts.features(instance_name="lab", source="registry")
    snapshot.assert_called_once_with(refresh=True)
    facts.connect.assert_not_called()
    assert report["result"] == (count == 1)
    if count == 1:
        assert report["source"] == "registry" and report["major_version"] == 15
        assert report["features"]["basic_ag"]["supported"]
        assert not report["features"]["s3_backup"]["supported"]


def test_no_unrecognized_source(facts):
    assert not facts.features(source="remote")["result"]
    facts.connect.assert_not_called()


@pytest.fixture
def inventory(monkeypatch):
    import json
    import subprocess

    from saltext.mssql.utils import _platform

    monkeypatch.setattr(_platform, "is_windows", lambda: True)
    monkeypatch.setenv("SystemRoot", "C:/Windows")
    managed = [
        ("MSSQLSERVER", 1), ("MSSQL$APP", 1), ("SQLAgent$APP", 2), ("SQLBrowser", 7),
        ("MSSQL$APP", 1), ("SQLAgent$APP2", 2), ("MSOLAP$APP", 5), ("NewType", 42),
    ]
    names = {name for name, _ in managed} | {"SQLWriter", "SQLTELEMETRY", "OtherService"}
    data = {
        "managed": [{"ServiceName": name, "SQLServiceType": n} for name, n in managed],
        "scm": [
            dict(Name=name, State="Stopped", StartMode="Manual", ProcessId=0, PathName="secret")
            for name in names
        ],
    }
    provider = Mock(return_value=Mock(stdout=json.dumps(data).encode(), returncode=0))
    monkeypatch.setattr(subprocess, "run", provider)
    return provider, data


def test_local_services(facts, inventory):
    result = facts.services()
    assert result["result"]
    items = result["services"]
    assert [row["name"] for row in items] == sorted(
        ["MSSQLSERVER", "MSSQL$APP", "SQLAgent$APP", "SQLAgent$APP2", "SQLBrowser",
         "MSOLAP$APP", "NewType", "SQLWriter", "SQLTELEMETRY"], key=str.casefold
    )
    rows = {row["name"]: row for row in items}
    assert rows["NewType"]["sql_service_type"] == 42
    assert rows["SQLWriter"]["instance_name"] is None
    assert rows["SQLBrowser"]["instance_name"] is None
    assert rows["MSSQLSERVER"] == dict(
        name="MSSQLSERVER", instance_name="MSSQLSERVER", service_type="DatabaseEngine",
        sql_service_type=1, state="Stopped", start_mode="Manual", process_id=0,
    )
    assert "secret" not in str(items)
    facts.connect.assert_not_called()


def test_exact_service_filters(facts, inventory):
    result = facts.services(instance_name=["app"], service_type=["sqlserveragent", "DatabaseEngine"])
    assert [x["name"] for x in result["services"]] == ["MSSQL$APP", "SQLAgent$APP"]
    assert facts.services(instance_name="APP", service_type="SQLServerBrowser")["services"] == []
    assert facts.services(instance_name="MSSQLSERVER", service_type="DatabaseEngine")["services"]
    calls = inventory[0].call_args_list
    assert len(calls) == 3 and calls[0] == calls[1] == calls[2]


@pytest.mark.parametrize("kwargs", [{"instance_name": "*"}, {"instance_name": []},
                                    {"service_type": "what"}, {"service_type": [1]}])
def test_invalid_filter_before_provider(facts, inventory, kwargs):
    assert not facts.services(**kwargs)["result"]
    inventory[0].assert_not_called()


@pytest.mark.parametrize("failure", ["denied", "conflict", "missing", "malformed"])
def test_failed_service_read_is_not_absence(facts, inventory, failure, caplog):
    import json

    provider, data = inventory
    if failure == "denied":
        provider.side_effect = RuntimeError("secret")
    elif failure == "conflict":
        data["managed"].append(dict(ServiceName="MSSQLSERVER", SQLServiceType=3))
    elif failure == "missing":
        data["scm"] = []
    else:
        data["managed"][0]["SQLServiceType"] = True
    provider.return_value.stdout = json.dumps(data).encode()
    assert facts.services() == {"result": False, "error": "Local SQL service inventory unavailable"}
    assert "secret" not in caplog.text
