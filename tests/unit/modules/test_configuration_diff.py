"""Offline checks for the read-only configuration comparison."""
import json
from unittest.mock import Mock

import pytest

from saltext.mssql.modules import win_mssql_configuration_mod as cfg


def row(name, configured, active, dynamic=True):
    return {"name": name, "value": configured, "value_in_use": active,
            "minimum": 0, "maximum": 100, "is_dynamic": dynamic, "is_advanced": 0}


@pytest.fixture
def catalog(monkeypatch):
    connect = Mock()
    query = Mock(return_value={"rows": [
        row("remote access", 1, 0, False),
        row("user options", 1, 0),
        row("cost threshold for parallelism", 5, 5),
        row("min server memory (MB)", 0, 16),
        row("unrequested", 1, 0, False),
    ]})
    monkeypatch.setattr(cfg, "__pillar__", {}, raising=False)
    monkeypatch.setattr(cfg, "connect", connect)
    monkeypatch.setattr(cfg, "execute_query", query)
    return connect, query


def test_ambiguous_unrelated_catalog_fails_consistently(catalog):
    catalog[1].return_value["rows"].append(row("USER OPTIONS", 1, 0))
    assert cfg.diff({"remote access": 1})["result"] is False


def test_bulk_comparison(catalog):
    connect, query = catalog
    options = {"REMOTE ACCESS": "1", "user options": 0,
               "cost threshold for parallelism": 10, "min server memory (MB)": 0}
    result = cfg.diff(options, instance_name="LAB")
    connect.assert_called_once_with("LAB", {}, 5, "master")
    query.assert_called_once()
    sql = query.call_args.args[1].strip().lower()
    assert sql.startswith("select ") and "from sys.configurations" in sql
    assert ";" not in sql and "reconfigure" not in sql and "remote access" not in sql
    connect.return_value.close.assert_called_once_with()
    connect.return_value.cursor.assert_not_called()
    assert json.loads(json.dumps(result)) == result
    assert result["result"] is True and result["compliant"] is False
    assert result["counts"] == {"checked": 4, "different": 3, "configured": 2,
                                "active": 2, "pending": 2, "pending_restart": 1}
    differences = result["differences"]
    assert set(differences) == {"remote access", "user options", "cost threshold for parallelism"}
    assert differences["remote access"] == {
        "desired": 1, "configured": 1, "active": 0, "configured_matches": True,
        "active_matches": False, "pending": True, "pending_restart": True,
    }
    assert differences["user options"]["active_matches"] is True
    assert differences["user options"]["pending_restart"] is False
    assert differences["cost threshold for parallelism"]["pending"] is False
    assert options["REMOTE ACCESS"] == "1"


@pytest.mark.parametrize("options", [None, [], {}, {1: 0}, {" ": 1}, {"remote access": True},
                                     {"a": 1, "A": 1}, {"a": 1.2}, {"a": "1;"}])
def test_invalid_before_read(catalog, options):
    result = cfg.diff(options)
    assert result["result"] is False and result["error"]
    catalog[0].assert_not_called()


@pytest.mark.parametrize("options", [{"unknown": 1}, {"remote access": 101}])
def test_invalid_option(catalog, options):
    result = cfg.diff(options)
    assert result["result"] is False and result["error"]
    assert "compliant" not in result
    catalog[1].assert_called_once()


def test_clean_effective_default(catalog):
    result = cfg.diff({"min server memory (MB)": 0})
    assert result["result"] is True and result["compliant"] is True
    assert result["differences"] == {} and result["counts"]["pending"] == 0


@pytest.mark.parametrize("failure", ["denied", "empty", "duplicate", "null", "bad_flag"])
def test_unreadable_catalog(catalog, failure):
    connect, query = catalog
    rows = query.return_value["rows"]
    if failure == "denied":
        query.side_effect = PermissionError("PWD=secret")
    elif failure == "empty":
        rows.clear()
    elif failure == "duplicate":
        rows.append(row("REMOTE ACCESS", 1, 0))
    elif failure == "null":
        rows[0]["value_in_use"] = None
    else:
        rows[0]["is_dynamic"] = "secret"
    result = cfg.diff({"remote access": 1})
    assert result == {"result": False, "error": "Cannot read SQL Server configuration"}
    connect.return_value.close.assert_called_once_with()
