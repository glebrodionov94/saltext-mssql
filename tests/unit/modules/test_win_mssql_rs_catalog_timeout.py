"""Local Report Server catalog mutations using doubles only."""

import os
import subprocess
from unittest.mock import Mock

import pytest

from saltext.mssql.modules import win_mssql_rs_catalog_mod as api
from saltext.mssql.utils import _rs_catalog_provider as provider


@pytest.fixture
def catalog(monkeypatch):
    row = dict(
        name="SSRS", provider=16, native=True, initialized=True, installation=True,
        identity="PRIVATE", machine="LAB", server="LAB", database="ReportServer",
        logon_type=2, logon_timeout=15, query_timeout=120,
        methods=["SetDatabaseLogonTimeout", "SetDatabaseQueryTimeout"],
        setters={"SetDatabaseLogonTimeout": "LogonTimeout", "SetDatabaseQueryTimeout": "QueryTimeout"},
    )
    read = Mock(side_effect=lambda name: row.copy())
    write = Mock(side_effect=AssertionError("Unexpected write"))
    monkeypatch.setattr(provider, "_read", read)
    monkeypatch.setattr(provider, "_set_timeout", write, raising=False)
    return row, read, write


def test_preview_consent_and_noop(catalog):
    row, read, write = catalog
    preview = api.manage_timeouts(settings=dict(query_timeout=60, logon_timeout=15), test=True)
    assert preview["result"] is True and preview["status"] == "planned" and not preview["changes"]
    assert preview["plan"] == {"query_timeout": {"old": 120, "new": 60}}
    assert "PRIVATE" not in str(preview)
    assert api.manage_timeouts(settings=dict(query_timeout=60))["result"] is False
    for test in (False, True):
        result = api.manage_timeouts(settings=dict(logon_timeout=15), test=test)
        assert result["result"] is True and not result["changes"]
    assert read.call_count == 4
    write.assert_not_called()


@pytest.mark.parametrize("status", [0, -1, None, False, "0", RuntimeError("PRIVATE")])
def test_readback_and_partial_failure(catalog, status):
    row, read, write = catalog

    def apply(snapshot, key, value):
        assert snapshot == row
        if key == "query_timeout" and status is not None:
            if isinstance(status, Exception):
                raise status
            if type(status) is not int or status != 0:
                return status
        if key != "query_timeout" or status is not None:
            row[key] = value
        return 0

    write.side_effect = apply
    result = api.manage_timeouts(settings=dict(query_timeout=60, logon_timeout=30), confirm=True)
    assert "PRIVATE" not in str(result)
    assert write.call_count == 2
    assert result["changes"]["logon_timeout"] == {"old": 15, "new": 30}
    if type(status) is int and status == 0:
        assert result["result"] is True and read.call_count == 3
        assert api.manage_timeouts(settings=dict(query_timeout=60, logon_timeout=30), confirm=True)["changes"] == {}
        assert write.call_count == 2
    else:
        assert result["result"] is False and result["status"] == "partial" and "query_timeout" in result["error"]["message"]
        assert "query_timeout" not in result["changes"]


@pytest.mark.parametrize("failure", ["identity", "database", "query_timeout", "read", "refused"])
def test_stop_after_first_unverified_write(catalog, failure):
    row, read, write = catalog

    def apply(snapshot, key, value):
        row[key] = value
        if failure == "read":
            read.side_effect = PermissionError("PRIVATE")
        elif failure == "refused":
            return -1
        else:
            row[failure] = 90 if failure == "query_timeout" else "Other"
        return 0

    write.side_effect = apply
    result = api.manage_timeouts(settings=dict(query_timeout=60, logon_timeout=30), confirm=True)
    assert result["result"] is False and "PRIVATE" not in str(result)
    assert write.call_count == 1
    assert not result["changes"]


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell CIM doubles")
@pytest.mark.parametrize("parameter", ["LogonTimeout", "QueryTimeout", "Invalid"])
def test_powershell_timeout_protocol(monkeypatch, parameter):
    doubles = r"""
function Get-CimClass($Namespace, $ClassName) {
    $settings = foreach ($kind in 'Logon','Query') {
        $arg = if ($kind -eq 'Query') { 'ARGUMENT' } else { 'LogonTimeout' }
        [pscustomobject]@{Name="SetDatabase${kind}Timeout";Parameters=@(
            [pscustomobject]@{Name=$arg;CimType='SInt32';Qualifiers=@{In=@{Value=$true}}}
            [pscustomobject]@{Name='HRESULT';CimType='SInt32';Qualifiers=@{Out=@{Value=$true}}}
        )}
    }
    [pscustomobject]@{CimClassMethods=$settings}
}
function Get-CimInstance($Namespace, $ClassName, $Property) {
    if ($ClassName -eq '__NAMESPACE') { return [pscustomobject]@{Name='v15'} }
    if ($Namespace -ne 'root\Microsoft\SQLServer\ReportServer\RS_PBIRS\v15\Admin') { exit 2 }
    [pscustomobject]@{
        InstanceName='PBIRS'; InstallationID='PRIVATE'; IsSharePointIntegrated=$false
        IsInitialized=$true; DatabaseServerName=[Environment]::MachineName
        DatabaseName='ReportServer'; DatabaseLogonType=2
        Version=$(if ('Version' -in $Property) { '15.0.1.2' })
        DatabaseLogonTimeout=15; DatabaseQueryTimeout=120
    }
}
function Invoke-CimMethod($InputObject, $MethodName, $Arguments) {
    if ($InputObject.InstallationID -cne 'PRIVATE' -or $Arguments.Count -ne 1) { exit 3 }
    if ($MethodName -cne 'SetDatabaseQueryTimeout' -or $Arguments.ARGUMENT -ne 60) { exit 4 }
    [pscustomobject]@{HRESULT=0}
}
""".replace("ARGUMENT", parameter)
    monkeypatch.setattr(provider, "_SCRIPT", doubles + provider._SCRIPT)
    original = provider._WRITE
    monkeypatch.setattr(provider, "_WRITE", doubles + original)
    row = provider._read("PBIRS")
    if parameter == "Invalid":
        assert api.manage_timeouts("PBIRS", settings=dict(query_timeout=60), test=True)["result"] is False
        return
    assert provider._set_timeout(row, "query_timeout", 60) == 0
    if parameter == "LogonTimeout":
        logon = doubles.replace("SetDatabaseQueryTimeout", "SetDatabaseLogonTimeout")
        monkeypatch.setattr(provider, "_WRITE", logon + original)
        assert provider._set_timeout(row, "logon_timeout", 60) == 0
        monkeypatch.setattr(provider, "_WRITE", doubles + original)
        assert api.plan("upgrade", name="PBIRS")["script_inputs"]["ServerVersion"] == "15.0.1.2"
    if parameter == "QueryTimeout":
        for response in ("HRESULT=-1", "HRESULT=$false", "ReturnValue=0", "HRESULT=0;ReturnValue=1",
                         "HRESULT=0;ReturnValue=$false"):
            monkeypatch.setattr(provider, "_WRITE", (doubles + original).replace("HRESULT=0", response))
            with pytest.raises(subprocess.CalledProcessError):
                provider._set_timeout(row, "query_timeout", 60)
        monkeypatch.setattr(provider, "_WRITE", doubles + original)
        for old, new in (
            ("DatabaseLogonType=2", "DatabaseLogonType='2'"),
            ("IsInitialized=$true", "IsInitialized='False'"),
            ("DatabaseQueryTimeout=120", "DatabaseQueryTimeout='120'"),
        ):
            monkeypatch.setattr(provider, "_WRITE", doubles.replace(old, new) + original)
            with pytest.raises(subprocess.CalledProcessError):
                provider._set_timeout(row, "query_timeout", 60)
        monkeypatch.setattr(provider, "_WRITE", doubles + original)
    row["identity"] = "Other"
    with pytest.raises(subprocess.CalledProcessError):
        provider._set_timeout(row, "query_timeout", 60)


@pytest.mark.parametrize("options", [
    {}, {"unknown": 1}, {"logon_timeout": None, "query_timeout": 1}, {"query_timeout": True}, {"query_timeout": 0}, {"query_timeout": 2**31},
    {"logon_timeout": "15"}, {"query_timeout": 15, "confirm": 1},
    {"logon_timeout": 30, "test": None}, {"logon_timeout": 30, "name": "REMOTE"},
])
def test_invalid_before_discovery(catalog, options):
    _, read, write = catalog
    flags = {k: options[k] for k in ("test", "confirm", "name") if k in options}
    settings = {k: v for k, v in options.items() if k not in flags}
    assert api.manage_timeouts(settings=settings, **flags)["result"] is False
    read.assert_not_called()
    write.assert_not_called()


@pytest.mark.parametrize("override", [
    {"identity": 1}, {"identity": " "}, {"initialized": False}, {"logon_type": 0},
    {"server": "REMOTE"}, {"provider": 13}, {"methods": ["SetDatabaseLogonTimeout"]},
    {"setters": {"SetDatabaseLogonTimeout": "LogonTimeout", "SetDatabaseQueryTimeout": "BAD"}},
    {"query_timeout": 2**31},
])
def test_validate_both_before_first_write(catalog, override):
    row, _, write = catalog
    row.update(override)
    result = api.manage_timeouts(settings=dict(logon_timeout=30, query_timeout=60), confirm=True)
    assert result["result"] is False and not result["changes"]
    write.assert_not_called()


def test_state_preview_noop_and_verified_partial(catalog, monkeypatch):
    from saltext.mssql.states import win_mssql_rs_catalog_mod as state

    row, _, write = catalog
    opts = {"test": True}
    monkeypatch.setattr(state, "__opts__", opts, raising=False)
    loader = {}
    monkeypatch.setattr(state, "__salt__", loader, raising=False)
    assert state.__virtual__()[0] is False
    loader["win_mssql_rs_catalog.manage_timeouts"] = api.manage_timeouts
    assert state.__virtual__() == "win_mssql_rs_catalog"
    assert state.timeouts("SSRS", settings=dict(query_timeout=60), confirm=True)["result"] is None
    assert state.timeouts("SSRS", settings=dict(query_timeout=120))["result"] is True
    opts["test"] = False
    assert state.timeouts("SSRS", settings=dict(query_timeout=60))["result"] is False
    write.assert_not_called()

    def apply(snapshot, key, value):
        if key == "query_timeout":
            raise PermissionError("PRIVATE")
        row[key] = value
        return 0

    write.side_effect = apply
    result = state.timeouts("SSRS", settings=dict(logon_timeout=30, query_timeout=60), confirm=True)
    assert result["name"] == "SSRS" and result["result"] is False
    assert result["changes"] == {"logon_timeout": {"old": 15, "new": 30}}
    assert "PRIVATE" not in str(result) and "query_timeout" in result["comment"]


@pytest.mark.parametrize("version", ["16.0.1000.7", "16", "PRIVATE", 16, None])
def test_upgrade_inputs_from_same_provider_without_generation(catalog, version):
    row, read, write = catalog
    row.update(version=version, methods=["GenerateDatabaseUpgradeScript"])
    read.side_effect = None
    read.return_value = row
    result = api.plan("upgrade")
    assert result["read_only"] and result["result"] is False and not result["changes"]
    assert "PRIVATE" not in str(result) and "schema" in str(result["blockers"])
    if version == "16.0.1000.7":
        assert result["script_inputs"] == {
            "DatabaseName": "ReportServer", "ServerVersion": "16.0.1000.7"
        }
    else:
        assert not result["script_inputs"] and "Version" in str(result["blockers"])
    read.assert_called_once_with("SSRS", upgrade=True)
    write.assert_not_called()
