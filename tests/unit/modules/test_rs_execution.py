"""Local execution log summary: no live CIM, ODBC or report data."""

from unittest.mock import patch

import pytest

from saltext.mssql.modules import win_mssql_rs_ops_mod as api
from saltext.mssql.utils import _connection
from saltext.mssql.utils import _rs_catalog_provider as catalog


@pytest.fixture
def binding(monkeypatch):
    monkeypatch.setattr(api, "__pillar__", {}, raising=False)
    with patch.object(catalog, "_read") as read, patch.object(_connection, "connect") as connect:
        read.return_value = {
            "name": "SSRS",
            "provider": 16,
            "native": True,
            "initialized": True,
            "installation": True,
            "machine": "LAB",
            "server": r"LAB\SQL1",
            "database": "Reports65",
            "logon_type": 2,
            "logon_timeout": 15,
            "query_timeout": 120,
            "methods": ["InitializeReportServer"],
        }
        yield read, connect


def test_counts_only_in_configured_catalog(binding):
    read, connect = binding
    conn = connect.return_value
    cursor = conn.cursor.return_value
    cursor.fetchone.return_value = (7, 5)
    assert api.execution_summary(database="Reports65", hours=6) == {
        "result": True,
        "hours": 6,
        "total": 7,
        "succeeded": 5,
        "other": 2,
    }
    read.assert_called_once_with("SSRS")
    connect.assert_called_once_with("SQL1", api.__pillar__, database="Reports65")
    assert conn.timeout == 15
    cursor.execute.assert_called_once()
    sql, params = cursor.execute.call_args.args
    assert params == (-6,)
    assert "FROM dbo.ExecutionLog3" in sql and "COUNT_BIG" in sql and "rsSuccess" in sql
    assert "TimeStart >= DATEADD(hour, ?," in sql and "TimeStart <" in sql
    for field in ("Reports65", "UserName", "Parameters", "ItemPath", "AdditionalInfo", "SELECT *"):
        assert field not in sql
    cursor.close.assert_called_once_with()
    conn.close.assert_called_once_with()


@pytest.mark.parametrize("hours", [0, 169, True, 2.5, None, "24"])
def test_bounds_before_discovery(binding, hours):
    read, connect = binding
    assert api.execution_summary("Reports65", hours=hours)["result"] is False
    read.assert_not_called()
    connect.assert_not_called()


@pytest.mark.parametrize("database", [None, "", "master", "Reports65;SERVER=secret", "x.y"])
def test_reject_invalid_database_before_discovery(binding, database):
    read, connect = binding
    result = api.execution_summary(database)
    assert result["result"] is False and "secret" not in str(result)
    read.assert_not_called()
    connect.assert_not_called()


@pytest.mark.parametrize(
    "settings",
    [
        {"server": r"secret\SQL1"},
        {"database": "reports65"},
        {"initialized": False},
        {"server": None, "database": None, "initialized": False},
    ],
)
def test_refuse_unverified_binding_before_odbc(binding, settings):
    read, connect = binding
    read.return_value.update(settings)
    result = api.execution_summary("Reports65")
    assert result["result"] is False and "secret" not in str(result)
    connect.assert_not_called()


@pytest.mark.parametrize("row", [None, (1, "secret"), (True, 1), (2, -1), (1, 2), (10001, 4)])
def test_invalid_or_over_budget_counts_fail_closed(binding, row):
    _, connect = binding
    cursor = connect.return_value.cursor.return_value
    cursor.fetchone.return_value = row
    result = api.execution_summary("Reports65")
    assert result["result"] is False and "total" not in result and "secret" not in str(result)
    assert "TOP (10001)" in cursor.execute.call_args.args[0]


@pytest.mark.parametrize("stage", ["connect", "execute", "fetchone", "close"])
def test_no_provider_text_or_false_zero(binding, stage, caplog):
    _, connect = binding
    conn = connect.return_value
    cursor = conn.cursor.return_value
    cursor.fetchone.return_value = (0, 0)
    operation = connect if stage == "connect" else getattr(cursor, stage)
    operation.side_effect = RuntimeError("secret-user /private/report secret-params")
    result = api.execution_summary("Reports65")
    assert result["result"] is False and "total" not in result
    assert "secret" not in str(result) + caplog.text
    if stage != "connect":
        cursor.close.assert_called_once_with()
        conn.close.assert_called_once_with()


@pytest.mark.parametrize("hours, count", [(1, 0), (168, 10000)])
def test_pbirs_default_instance_inclusive_limits(binding, hours, count):
    read, connect = binding
    read.return_value.update(name="PBIRS", server="LAB")
    connect.return_value.cursor.return_value.fetchone.return_value = (count, count)
    assert api.execution_summary("Reports65", name="pbirs", hours=hours) == {
        "result": True,
        "hours": hours,
        "total": count,
        "succeeded": count,
        "other": 0,
    }
    read.assert_called_once_with("PBIRS")
    connect.assert_called_once_with("MSSQLSERVER", api.__pillar__, database="Reports65")


def test_no_remote_override_or_implicit_database(binding):
    read, connect = binding
    with pytest.raises(TypeError):
        api.execution_summary()
    with pytest.raises(TypeError):
        api.execution_summary("Reports65", server="secret")
    assert api.execution_summary("Reports65", name="secret")["result"] is False
    read.assert_not_called()
    connect.assert_not_called()
    assert "win_mssql_rs_ops.execution_summary database=" in api.execution_summary.__doc__
