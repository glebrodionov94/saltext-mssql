"""Read-only local Report Server catalog contracts."""

import json
import os
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from saltext.mssql.modules import win_mssql_rs_catalog_mod as api
from saltext.mssql.utils import _rs_catalog_provider


def test_catalog_loader():
    with patch.object(api, "_is_windows", return_value=True):
        assert api.__virtual__() == "win_mssql_rs_catalog"
    with patch.object(api, "_is_windows", return_value=False):
        assert api.__virtual__()[0] is False
    assert "win_mssql_rs_catalog.info" in api.info.__doc__


_METHODS = [
    "ListReportServersInDatabase",
    "GenerateDatabaseCreationScript",
    "GenerateDatabaseRightsScript",
    "GenerateDatabaseUpgradeScript",
    "SetDatabaseConnection",
    "InitializeReportServer",
    "SetDatabaseLogonTimeout",
    "SetDatabaseQueryTimeout",
]


def _response(**overrides):
    values = dict(
        name="SSRS",
        native=True,
        provider=16,
        initialized=True,
        installation=True,
        database="ReportServer",
        machine="LAB",
        server=r"LAB\ERP",
        logon_type=2,
        logon_timeout=15,
        query_timeout=120,
        identity="installation",
        setters={"SetDatabaseQueryTimeout": "QueryTimeout", "SetDatabaseLogonTimeout": "LogonTimeout"},
        methods=_METHODS + ["UNRELATED"],
        other="SENTINEL",
    )
    values.update(overrides)
    return SimpleNamespace(returncode=0, stdout=json.dumps(values).encode())


@pytest.fixture
def probe():
    with patch("subprocess.run", return_value=_response()) as run, patch(
        "saltext.mssql.utils._platform.require_windows"
    ), patch.dict("os.environ", {"SystemRoot": "C:/Windows"}):
        yield run


def test_catalog_info(probe):
    result = api.info(name="ssrs")
    assert result["result"] is True
    assert result["exists"] and result["item"]["id"] == {"name": "SSRS"}
    assert result["item"]["state"] == {
        "provider": 16,
        "installation": True,
        "initialized": True,
        "instance_name": "ERP",
        "database": "ReportServer",
        "logon_type": 2,
        "logon_timeout": 15,
        "query_timeout": 120,
    }
    assert result["item"]["metadata"]["advertised_methods"] == sorted(_METHODS)
    assert "SENTINEL" not in str(result)
    probe.assert_called_once()
    script = probe.call_args.args[0][-1]
    assert "Get-CimClass" in script and "MSReportServer_ConfigurationSetting" in script
    for token in ("Invoke-", "Set-Cim", "-ComputerName", "-CimSession", "DatabaseLogonAccount"):
        assert token not in script
    assert probe.call_args.kwargs["input"] == b"SSRS"


@pytest.mark.parametrize("name", [None, "SSRS\\REMOTE", "PBIRS\n", "ſsrs", 12, "SENTINEL"])
def test_only_known_products_before_probe(probe, name):
    report = api.info(name)
    assert report["result"] is False and "SENTINEL" not in str(report)
    probe.assert_not_called()


@pytest.mark.parametrize(
    "overrides",
    [
        {"name": "PBIRS"}, {"native": 1}, {"provider": 13}, {"provider": "16"},
        {"server": "SENTINEL"}, {"server": r"LAB\BAD\ALIAS"}, {"machine": None},
        {"server": None}, {"database": ""}, {"database": "PWD=SENTINEL"},
        {"database": None, "server": None}, {"logon_type": False}, {"logon_type": 3},
        {"query_timeout": -1}, {"logon_timeout": True}, {"query_timeout": 2**32},
        {"initialized": "true"}, {"installation": False}, {"methods": None},
        {"methods": "SetDatabaseConnection"}, {"methods": []},
    ],
)
def test_unsupported_or_malformed_provider_data(probe, overrides):
    probe.return_value = _response(**overrides)
    result = api.info()
    assert result["result"] is False and result["changes"] == {}
    assert "SENTINEL" not in str(result) and "catalog" not in result


def test_provider_error_not_propagated(probe, caplog):
    probe.side_effect = PermissionError("SENTINEL")
    result = api.info()
    assert result["result"] is False and "rights" in result["error"]
    assert "SENTINEL" not in str(result) + caplog.text


def test_default_local_and_fresh_provider(probe):
    probe.return_value = _response(name="PBIRS", server="lab", query_timeout=0)
    assert api.info("PBIRS")["item"]["state"]["instance_name"] == "MSSQLSERVER"
    probe.return_value = _response(database=None, server="", initialized=False, logon_type=None)
    state = api.info()["item"]["state"]
    assert state["database"] is state["instance_name"] is state["logon_type"] is None


def test_timeout_diff_only_for_changed_fields(probe):
    report = api.plan("timeouts", settings=dict(query_timeout=30, logon_timeout=15))
    assert report["result"] is True and report["changes"] == {}
    assert report["proposed"] == {"query_timeout": {"old": 120, "new": 30}}
    assert report["required_methods"] == ["SetDatabaseQueryTimeout"]
    assert report["manual_checks"] and report["read_only"] is True
    assert api.plan("timeouts", settings=dict(query_timeout=120))["proposed"] == {}
    assert probe.call_count == 2


@pytest.mark.parametrize("value", [None, "15", True, False, 0, -1, 1.5, 2**31])
def test_reject_unsafe_timeout(probe, value):
    assert api.plan("timeouts", settings=dict(query_timeout=value))["result"] is False
    probe.assert_not_called()


def test_missing_timeout_method_and_probe_failure(probe):
    probe.return_value = _response(methods=["SetDatabaseQueryTimeout"])
    report = api.plan("timeouts", settings=dict(logon_timeout=30))
    assert report["result"] is False and "SetDatabaseLogonTimeout" in report["missing_methods"]
    probe.side_effect = TimeoutError("SENTINEL")
    report = api.plan("timeouts", settings=dict(logon_timeout=30))
    assert report["result"] is False and "SENTINEL" not in str(report)


_TARGET = {"instance_name": "MSSQLSERVER", "database": "ReportServerNew"}


@pytest.mark.parametrize(
    "action,options",
    [
        ("create", {}), ("rebind", {"database": "Reports"}),
        ("rebind", dict(_TARGET, database="master")),
        ("create", dict(_TARGET, instance_name=r"REMOTE\DB")),
        ("rebind", dict(_TARGET, database="x;DROP")),
        ("rights", _TARGET), ("upgrade", {"settings": {"query_timeout": 30}}),
        ("timeouts", dict(_TARGET, settings={"query_timeout": 30})), ("SENTINEL", {}), ([], {}),
    ],
)
def test_reject_ambiguous_plans_before_probe(probe, action, options):
    result = api.plan(action, **options)
    assert result["result"] is False and "SENTINEL" not in str(result)
    probe.assert_not_called()


def test_fresh_catalog_vs_rebind(probe):
    assert api.plan("create", **_TARGET)["result"] is False
    review = api.plan("rebind", **_TARGET)
    assert review["result"] is True and review["changes"] == {}
    assert review["proposed"]["database"]["new"] == "ReportServerNew"
    assert review["required_methods"] == ["SetDatabaseConnection"]
    assert "backup" in str(review["manual_checks"]).lower()
    same = api.plan("rebind", database="ReportServer", instance_name="erp")
    assert same["proposed"] == {} and same["required_methods"] == []
    probe.return_value = _response(database="", server="", initialized=False)
    assert api.plan("rebind", **_TARGET)["result"] is False
    assert api.plan("rights")["result"] is False
    create = api.plan("create", **_TARGET)
    assert create["result"] is True
    assert create["required_methods"] == [
        "GenerateDatabaseCreationScript", "GenerateDatabaseRightsScript", "SetDatabaseConnection"
    ]


def test_no_login_adoption_or_upgrade_assumptions(probe):
    rights = api.plan("rights")
    assert rights["result"] is True
    assert rights["required_methods"] == ["GenerateDatabaseRightsScript"]
    upgrade = api.plan("upgrade")
    assert upgrade["result"] is False and "schema" in str(upgrade["blockers"]).lower()
    assert upgrade["required_methods"] == ["GenerateDatabaseUpgradeScript"]
    probe.return_value = _response(logon_type=1)
    assert api.plan("rights")["result"] is False
    assert api.plan("rebind", **_TARGET)["result"] is False


def test_initialization_requires_independent_registration_verification(probe):
    report = api.plan("initialize")
    assert report["result"] is True and not report["proposed"] and not report["required_methods"]
    probe.return_value = _response(initialized=False)
    report = api.plan("initialize")
    assert report["result"] is False and report["required_methods"] == ["InitializeReportServer"]
    assert "registration" in str(report["blockers"]).lower()


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell projection fixture")
def test_powershell_projection_with_local_cim_doubles(monkeypatch):
    # Exercise the actual script and stdin protocol without querying any provider.
    doubles = r"""
function Get-CimClass($Namespace, $ClassName) {
    if ($Namespace -ne 'root\Microsoft\SQLServer\ReportServer\RS_PBIRS\v15\Admin') { exit 2 }
    $params = @(
        [pscustomobject]@{Name='QueryTimeout'; CimType='SInt32'; Qualifiers=@{In=@{Value=$true}}}
        [pscustomobject]@{Name='HRESULT'; CimType='SInt32'; Qualifiers=@{Out=@{Value=$true}}}
    )
    [pscustomobject]@{CimClassMethods=@([pscustomobject]@{Name='SetDatabaseQueryTimeout'; Parameters=$params})}
}
function Get-CimInstance($Namespace, $ClassName, $Property) {
    if ($ClassName -eq '__NAMESPACE') { return [pscustomobject]@{Name='v15'} }
    if ($ClassName -ne 'MSReportServer_ConfigurationSetting' -or $Property.Count -ne 9) { exit 3 }
    [pscustomobject]@{
        InstanceName='PBIRS'; InstallationID='fixture'; IsSharePointIntegrated=$false
        IsInitialized=$true; DatabaseServerName=[Environment]::MachineName
        DatabaseName='ReportServer'; DatabaseLogonType=2
        DatabaseLogonTimeout=15; DatabaseQueryTimeout=120
    }
}
"""
    monkeypatch.setattr(_rs_catalog_provider, "_SCRIPT", doubles + _rs_catalog_provider._SCRIPT)
    result = api.plan("timeouts", name="PBIRS", settings=dict(query_timeout=30))
    assert result["result"] is True
    assert result["advertised_methods"] == ["SetDatabaseQueryTimeout"]
    assert result["catalog"]["provider"] == 15
    assert result["proposed"] == {"query_timeout": {"old": 120, "new": 30}}
