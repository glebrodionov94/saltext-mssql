"""Offline contract tests. Never discover services or open an actual connection."""

import json
import sys
from unittest.mock import Mock

import pytest

from tests.qualification import lab_preflight as gate


PREFIX = ["--read-only", "LAB01", "MSSQLSERVER"]
CERT = "a" * 40


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["LAB01", "MSSQLSERVER", "host"],
        ["--apply", *PREFIX[1:], "wsfc"],
        ["--read-only", "OTHER", "MSSQLSERVER", "host"],
        ["--read-only", "LAB01", "OTHER", "SSRS"],
        ["--read-only", "LAB01", r"OTHER\MSSQLSERVER", "wsfc"],
        [*PREFIX, "replication"],
        [*PREFIX, "PBIRS", CERT],
        [*PREFIX, "host", "not-a-thumbprint"],
        [*PREFIX, "wsfc", "--confirm"],
    ],
)
def test_refuse_before_discovery_or_sql(monkeypatch, argv):
    monkeypatch.setattr(gate.socket, "gethostname", lambda: "LAB01")
    collect = Mock()
    monkeypatch.setattr(gate, "collect", collect)
    code, report = gate.preflight(argv)
    assert (code, report) == (2, {"status": "refused"})
    collect.assert_not_called()


@pytest.fixture
def lab(monkeypatch):
    monkeypatch.setattr(gate.socket, "gethostname", lambda: "LAB01")
    monkeypatch.setattr(gate, "require_windows", lambda: None)
    engine = {"instance": "MSSQLSERVER", "service": "MSSQLSERVER", "id": "MSSQL15.LAB"}
    monkeypatch.setattr(gate._windows_settings, "engine", lambda name: engine.copy())
    stub = Mock()
    stub.sql.return_value = {
        "machine": "LAB01", "instance": "MSSQLSERVER", "local_auth": 1, "fci": 0,
        "build": "15.0.2000.5", "engine": 2, "sysadmin": 1, "catalog_free": 1,
        "active": 1, "metadata": 1, "quorum": 1, "endpoint": 1, "ag_edition": 1,
    }
    stub.account = {
        "admin": True,
        "state": {"service": "MSSQLSERVER", "account": "private", "certificate": ""},
    }
    stub.tls = {
        "admin": True,
        "state": {
            "account": "private",
            "thumbprint": "",
            "force_encryption": False,
            "strict": False,
            "key_read": True,
        },
    }
    stub.windows.side_effect = [stub.account, stub.tls]
    stub.hadr.return_value = {"configured": True, "cluster": True, "admin": True}
    stub.inventory = {"admin": True, "installed": True, "version": "15.0.1.0"}
    stub.config = {
        "state": {
            "initialized": False,
            "database": "",
            "database_server": "",
            "identity": "private",
        }
    }
    stub.reporting.side_effect = [stub.inventory, stub.config]
    monkeypatch.setattr(gate, "probe_sql", stub.sql, raising=False)
    monkeypatch.setattr(gate._windows_provider, "run", stub.windows)
    monkeypatch.setattr(gate._reporting_provider, "run", stub.reporting)
    monkeypatch.setattr(gate._ha_service, "setting", stub.hadr)
    return stub


def run(*args, expected=3):
    code, report = gate.preflight([*PREFIX, *args])
    assert code == expected, report
    assert "private" not in json.dumps(report)
    assert CERT not in json.dumps(report)
    return report


def test_host_reads_only(lab):
    assert run("host", CERT, expected=0)["status"] == "observed"
    assert [c.args[0] for c in lab.windows.call_args_list] == ["account", "tls"]
    for c in lab.windows.call_args_list:
        assert len(c.args) == 2 and not c.kwargs  # no revision or password
    request = lab.windows.call_args.args[1]
    assert request["thumbprint"] == CERT and request["grant_key_read"] is False
    lab.sql.assert_not_called()


def test_missing_candidate_is_not_a_pass(lab):
    assert "certificate_selected" in run("host")["missing"]
    assert not lab.windows.call_args.args[1].get("thumbprint")


@pytest.mark.parametrize("value", [False, None, 1, "true"])
def test_private_key_requires_literal_access(lab, value):
    lab.tls["state"]["key_read"] = value
    assert "key_read" in run("host", CERT)["missing"]


def test_reject_insufficient_rights(lab):
    lab.account["admin"] = False
    assert "admin" in run("host", CERT)["missing"]
    assert lab.windows.call_count == 1


def test_identity_drift(lab):
    lab.tls["state"]["account"] = "other"
    assert "same_identity" in run("host", CERT)["missing"]


def test_inaccessible_certificate_stops_without_retry(lab):
    lab.windows.side_effect = [lab.account, PermissionError("private")]
    assert run("host", CERT, expected=4)["stage"] == "tls"
    assert lab.windows.call_count == 2


@pytest.mark.parametrize("product", ["SSRS", "PBIRS"])
def test_reporting_never_runs_setup_or_catalog_scripts(lab, product):
    run(product, expected=0)
    calls = [c.args for c in lab.reporting.call_args_list]
    assert calls == [(product, "inventory"), (product, "read")]
    assert not any(c.kwargs for c in lab.reporting.call_args_list)


def test_missing_product_skips_wmi(lab):
    lab.inventory.update(installed=False, version=None)
    assert "installed" in run("SSRS")["missing"]
    lab.reporting.assert_called_once_with("SSRS", "inventory")


@pytest.mark.parametrize("key", ["database", "database_server", "initialized"])
def test_refuse_existing_binding(lab, key):
    lab.config["state"][key] = True if key == "initialized" else "private"
    assert "unbound" in run("PBIRS")["missing"]


def test_refuse_existing_catalog_pair_or_orphan(lab):
    lab.sql.return_value["catalog_free"] = 0
    assert "catalog_free" in run("SSRS")["missing"]


def test_unavailable_reporting_wmi_not_clean_host(lab):
    lab.reporting.side_effect = [lab.inventory, RuntimeError("private")]
    assert run("PBIRS", expected=4)["stage"] == "report_wmi"
    assert lab.reporting.call_count == 2


@pytest.mark.parametrize(
    "key,value",
    [("machine", "OTHER"), ("instance", "OTHER"), ("local_auth", 0),
     ("fci", 1), ("build", "private")],
)
def test_sql_target_mismatch_stops_before_provider(lab, key, value):
    lab.sql.return_value[key] = value
    assert run("wsfc", expected=4)["stage"] == "sql"
    lab.hadr.assert_not_called()


def test_wsfc_local_observation_never_enables_hadr(lab):
    assert run("wsfc", expected=0)["status"] == "observed"
    lab.hadr.assert_called_once_with("MSSQLSERVER")


@pytest.mark.parametrize("key", ["active", "quorum", "endpoint", "metadata", "ag_edition"])
def test_wsfc_missing_sql_prerequisite(lab, key):
    lab.sql.return_value[key] = 0
    assert key in run("wsfc")["missing"]


@pytest.mark.parametrize("key", ["cluster", "configured"])
def test_wsfc_missing_windows_prerequisite(lab, key):
    lab.hadr.return_value[key] = False
    assert key in run("wsfc")["missing"]


@pytest.mark.parametrize("lane", ["SSRS", "PBIRS", "wsfc"])
def test_only_one_local_integrated_select(monkeypatch, lane):
    driver = Mock()
    monkeypatch.setitem(sys.modules, "pyodbc", driver)
    conn = driver.connect.return_value
    cursor = conn.cursor.return_value
    cursor.description = [("example",)]
    cursor.fetchall.return_value = [(1,)]
    assert gate.probe_sql(lane) == {"example": 1}
    driver.connect.assert_called_once_with(
        "DRIVER={ODBC Driver 17 for SQL Server};SERVER=lpc:.;"
        "DATABASE=master;Trusted_Connection=Yes;",
        timeout=5, autocommit=True,
    )
    assert conn.timeout == 5
    cursor.execute.assert_called_once()
    (sql,) = cursor.execute.call_args.args
    assert sql.startswith("SELECT ") and ";" not in sql
    assert ("sys.dm_hadr_cluster" in sql) == (lane == "wsfc")
    assert ("DB_ID(" in sql) == (lane != "wsfc")
    cursor.close.assert_called_once_with()
    conn.close.assert_called_once_with()


def test_ambiguous_result_closes_without_replay(monkeypatch):
    driver = Mock()
    monkeypatch.setitem(sys.modules, "pyodbc", driver)
    conn = driver.connect.return_value
    cursor = conn.cursor.return_value
    cursor.fetchall.return_value = [(1,), (2,)]
    with pytest.raises(ValueError):
        gate.probe_sql("wsfc")
    cursor.execute.assert_called_once()
    conn.close.assert_called_once_with()


def test_incomplete_registration_is_not_absence(lab):
    lab.reporting.side_effect = RuntimeError("private")
    report = run("SSRS", expected=4)
    assert report["stage"] == "inventory" and "installed" not in report


def test_limited_metadata_does_not_prove_catalog_absence(lab):
    lab.sql.return_value["sysadmin"] = 0
    assert "catalog_free" in run("PBIRS")["missing"]


def test_ha_timeout_is_not_reported_as_disabled(lab):
    lab.hadr.side_effect = TimeoutError("private")
    assert run("wsfc", expected=4)["stage"] == "hadr_wmi"
    lab.hadr.assert_called_once_with("MSSQLSERVER")


def test_unknown_runtime_hadr_is_not_reported_as_disabled(lab):
    lab.sql.return_value["active"] = None
    assert run("wsfc", expected=4)["stage"] == "sql"
    lab.hadr.assert_not_called()


def test_distinguish_pending_from_inactive(lab):
    lab.sql.return_value["active"] = 0
    assert run("wsfc")["restart_pending"] is True
    lab.hadr.return_value["configured"] = False
    assert run("wsfc")["restart_pending"] is False
