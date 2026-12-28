"""No PowerShell diagnostics in execution returns, state comments or logs."""

import json
import logging
import subprocess
from unittest.mock import Mock

import pytest

from saltext.mssql.modules import win_mssql_host_mod as host
from saltext.mssql.modules import win_mssql_reporting_mod as reporting
from saltext.mssql.states import win_mssql_reporting_mod as reports
from saltext.mssql.states import win_mssql_secure_connection_mod as tls
from saltext.mssql.states import win_mssql_service_account_mod as account
from saltext.mssql.utils import _reporting_provider, _windows_provider, _windows_settings

_SECRET = "synthetic-provider-canary"
_DETAIL = "DRIVER={fixture};SERVER=localhost;PWD=" + _SECRET
_TLS = dict(thumbprint="", force_encryption=False, strict=False, account="LocalSystem", key_read=True)
_INVENTORY = dict(installed=True, version="16.0.1", service="SQLServerReportingServices", admin=True)


def _reply(data, code=0):
    return subprocess.CompletedProcess(["powershell.exe"], code, json.dumps(data).encode(), _DETAIL.encode())


def _snapshot(state):
    return dict(state=state, revision="snapshot", admin=True)


def _clean(caplog, *values):
    text = json.dumps(values) + caplog.text
    for token in (_SECRET, "DRIVER=", "PWD=", "SERVER=localhost"):
        assert token not in text


@pytest.fixture
def run(monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    monkeypatch.setenv("SystemRoot", r"C:\Windows")
    for provider in (_windows_provider, _reporting_provider):
        monkeypatch.setattr(provider, "require_windows", lambda: None)
    instances = [{"name": "MSSQLSERVER", "instance_id": "MSSQL16.MSSQLSERVER"}]
    monkeypatch.setattr(_windows_settings, "discover_instances", lambda: instances)
    functions = {
        "win_mssql_host.manage_secure_connection": host.manage_secure_connection,
        "win_mssql_host.manage_service_account": host.manage_service_account,
        "win_mssql_reporting.manage": reporting.manage,
        "win_mssql_reporting.install": reporting.install,
        "win_mssql_reporting.create_catalog": reporting.create_catalog,
    }
    for state in (tls, reports, account):
        monkeypatch.setattr(state, "__opts__", {"test": False}, raising=False)
        monkeypatch.setattr(state, "__salt__", functions, raising=False)
    process = Mock()
    monkeypatch.setattr(subprocess, "run", process)
    return process


@pytest.mark.parametrize("mode", ["nonzero", "timeout", "nested", "malformed"])
def test_provider_failure_through_states(run, caplog, mode):
    if mode == "timeout":
        run.side_effect = subprocess.TimeoutExpired(["powershell.exe", _DETAIL], 90, stderr=_DETAIL.encode())
    elif mode == "malformed":
        run.return_value = subprocess.CompletedProcess([], 0, _DETAIL.encode())
    else:
        run.return_value = _reply({"error": {"message": _DETAIL}}, int(mode == "nonzero"))
    for result in (host.secure_connection_info(), reporting.info(),
                   tls.managed("MSSQLSERVER", "a" * 40), reports.managed("SSRS", settings={"reports_directory": "Portal"})):
        assert result["result"] is False and result["changes"] == {}
        assert result.get("error") or result["comment"]
        _clean(caplog, result)
    assert run.call_count == 4


@pytest.mark.parametrize("provider,args", [(_windows_provider, ("tls", {})),
                                           (_reporting_provider, ("SSRS", "inventory"))])
def test_exception_does_not_retain_subprocess_details(run, caplog, provider, args):
    run.side_effect = subprocess.TimeoutExpired(["powershell.exe", _DETAIL], 90, output=_DETAIL.encode())
    with pytest.raises(RuntimeError) as failure:
        provider.run(*args)
    assert failure.value.__context__ is None
    _clean(caplog, str(failure.value))


@pytest.mark.parametrize("operation,payload", [
    (host.secure_connection_info, _snapshot(dict(_TLS, error=_DETAIL))),
    (host.secure_connection_info, _snapshot(dict(_TLS, force_encryption=_DETAIL))),
    (reporting.info, dict(_INVENTORY, stderr=_DETAIL)),
    (reporting.info, dict(_INVENTORY, installed=_DETAIL)),
])
def test_reject_ambiguous_success(run, caplog, operation, payload):
    run.return_value = _reply(payload)
    result = operation()
    _clean(caplog, result)
    assert result["result"] is False and result["error"]


def test_installer_rejects_text_in_exit_code(run, caplog, monkeypatch):
    monkeypatch.setattr(reporting._rs.os.path, "isfile", lambda path: True)
    monkeypatch.setattr(reporting._rs._rs_ops_provider, "fixed_path", lambda *args: None)
    run.side_effect = [_reply(dict(_INVENTORY, installed=False, version=None)), _reply({"exit_code": _DETAIL})]
    result = reports.installed("SSRS", r"D:\Setup\SQLServerReportingServices.exe", "a" * 64, "Developer", True)
    assert run.call_count == 2 and result["result"] is False
    _clean(caplog, result)


@pytest.mark.parametrize("error", [ValueError, RuntimeError, OSError])
def test_unexpected_provider_exception(run, monkeypatch, caplog, error):
    monkeypatch.setattr(_windows_provider, "run", Mock(side_effect=error(_DETAIL)))
    monkeypatch.setattr(_reporting_provider, "run", Mock(side_effect=error(_DETAIL)))
    for result in (host.secure_connection_info(), reporting.info(),
                   tls.managed("MSSQLSERVER", "a" * 40), reports.managed("SSRS", settings={"reports_directory": "Portal"})):
        assert result["result"] is False and result["changes"] == {}
        _clean(caplog, result)
    run.assert_not_called()


def test_tls_failed_verification_preserves_write(run, monkeypatch, caplog):
    provider = Mock(side_effect=[_snapshot(_TLS), {"written": True}, RuntimeError(_DETAIL)])
    monkeypatch.setattr(_windows_provider, "run", provider)
    result = tls.managed("MSSQLSERVER", "a" * 40)
    assert provider.call_count == 3 and result["result"] is False
    assert result["changes"] == {} and "Verification failed" in result["comment"]
    _clean(caplog, result)


def test_account_write_failure_does_not_echo_stdin(run, monkeypatch, caplog):
    user = r"EXAMPLE\fixture"
    profile = {"account": user, "password": _SECRET}
    pillar = {"win_mssql": {"security": {"service_accounts": {"test": profile}}}}
    monkeypatch.setattr(host, "__pillar__", pillar, raising=False)
    current = dict(service="MSSQLSERVER", certificate="", account="LocalSystem")
    run.side_effect = [_reply(_snapshot(current)), _reply({"error": _DETAIL}, 1)]
    result = account.managed("DatabaseEngine", user, password_profile="test")
    assert run.call_count == 2 and result["result"] is False
    assert json.loads(run.call_args.kwargs["input"])["password"] == _SECRET
    _clean(caplog, result, run.call_args.args)


def test_catalog_connect_exception(run, monkeypatch, caplog):
    monkeypatch.setattr(reporting, "__pillar__", {}, raising=False)
    monkeypatch.setattr(_reporting_provider, "run", Mock(return_value=_snapshot({})))
    connect = Mock(side_effect=RuntimeError(_DETAIL))
    monkeypatch.setattr(reporting, "connect", connect)
    result = reports.catalog_present("SSRS")
    connect.assert_called_once()
    assert result["result"] is False
    _clean(caplog, result)


@pytest.mark.parametrize("field", ["identity", "reports_urls", "reports_ports", "use_ssl", None])
def test_configuration_schema(run, caplog, field):
    configuration = dict(
        report_server_ports=[], reports_ports=[443], logon_type=2, installation_id="fixture",
        database="ReportServer", database_server="localhost", initialized=True, identity="LocalSystem",
        version="16.0.1", report_server_directory="ReportServer", reports_directory="Reports",
        report_server_urls=[], reports_urls=["https://reports.example.org:443"], use_ssl=False, secure_connection_level=0,
    )
    if field is not None:
        configuration[field] = [_DETAIL] if field.endswith("s") else _DETAIL
    run.side_effect = [_reply(_INVENTORY), _reply(_snapshot(configuration))]
    result = reporting.info(configuration=True)
    assert run.call_count == 2
    _clean(caplog, result)
    if field is None:
        assert result["result"] is True and result["item"]["state"]["configuration"] == configuration
    else:
        assert result["result"] is False


@pytest.mark.parametrize("value", ["LocalSystem", _DETAIL])
def test_tls_snapshot_account(run, caplog, value):
    run.return_value = _reply(_snapshot(dict(_TLS, account=value)))
    result = host.secure_connection_info()
    _clean(caplog, result)
    assert result["result"] is (value == "LocalSystem")


@pytest.mark.parametrize("operation,state", [
    (host.service_account_info, dict(account="LocalSystem", service=_DETAIL, certificate="")),
    (lambda: host.firewall_info("fixture"), dict(service="MSSQLSERVER", protocol="TCP", port="1433",
                                              enabled=True, profiles=["Domain"], remote_addresses=[_DETAIL])),
])
def test_other_host_snapshots(run, caplog, operation, state):
    run.return_value = _reply(_snapshot(state))
    result = operation()
    run.assert_called_once()
    assert result["result"] is False
    _clean(caplog, result)


def test_known_code_does_not_forward_additional_diagnostics(run, caplog):
    run.return_value = _reply({"error": "certificate", "message": _DETAIL})
    result = tls.managed("MSSQLSERVER", "a" * 40)
    assert result["result"] is False and "LocalMachine/My" in result["comment"]
    _clean(caplog, result)
