"""Offline host reconciliation: use service, certificate and registry doubles only."""

import json
import os
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest

from saltext.mssql.modules import win_mssql_host_mod as host
from saltext.mssql.states import win_mssql_service_account_mod as service
from saltext.mssql.utils import _windows_provider as provider
from saltext.mssql.utils import _windows_settings as settings

SQL = "MSSQLSERVER"
TARGET = r"NT SERVICE\MSSQLSERVER"
ACCOUNT = dict(service=SQL, account=TARGET, certificate="")
TLS = dict(account=TARGET, strict=False, force_encryption=True, thumbprint="a" * 40, key_read=True)


def snapshot(state):
    return dict(state=state, admin=True, revision="configured")


@pytest.fixture
def rpc(monkeypatch):
    run = Mock()
    monkeypatch.setattr(provider, "run", run)
    instances = [{"name": SQL, "instance_id": "MSSQL16.MSSQLSERVER"}]
    monkeypatch.setattr(settings, "discover_instances", lambda: instances)
    functions = {"win_mssql_host.manage_service_account": host.manage_service_account}
    monkeypatch.setattr(service, "__salt__", functions, raising=False)
    monkeypatch.setattr(service, "__opts__", {"test": False}, raising=False)
    return run


def test_wrong_service_is_not_a_noop_or_a_write_target(rpc):
    rpc.return_value = snapshot(dict(ACCOUNT, service="SQLBrowser"))
    assert host.service_account_info()["result"] is False
    assert service.managed("DatabaseEngine", TARGET)["result"] is False
    rpc.return_value = snapshot(dict(ACCOUNT, service="SQLBrowser", account="LocalSystem"))
    assert host.manage_service_account("DatabaseEngine", TARGET, test=True)["result"] is False
    assert all(not call.kwargs for call in rpc.call_args_list)


@pytest.mark.parametrize("drift", [{"certificate": "b" * 40}, {"service": "SQLBrowser"}])
def test_account_followup_requires_original_prerequisites(rpc, drift):
    rpc.side_effect = [snapshot(dict(ACCOUNT, account="LocalSystem")), {"written": True},
                       snapshot(dict(ACCOUNT, **drift))]
    result = service.managed("DatabaseEngine", TARGET)
    assert result["result"] is False
    assert result["changes"] == {} and "Verification failed" in result["comment"]
    assert rpc.call_count == 3


def test_tls_must_verify_for_same_account(rpc):
    rpc.side_effect = [snapshot(dict(TLS, thumbprint="")), {"written": True},
                       snapshot(dict(TLS, account="LocalSystem"))]
    result = host.manage_secure_connection(thumbprint=TLS["thumbprint"], confirm=True)
    assert result["result"] is False
    assert result["changes"] == {} and result["status"] == "uncertain" and result["acknowledged"] is True
    assert rpc.call_count == 3


# Replace the registry entry point, not just the setters. No live CIM, WMI,
# registry, private key or service is required by these PowerShell tests.
_DOUBLES = r"""
$ErrorActionPreference = 'Stop'
function Stop-Request($reason) { throw $reason }
function Get-CimInstance($ClassName, $Filter) {
    if ($ClassName -eq 'Win32_Service') { return $service }
    if ($ClassName -eq 'Win32_Process') { return $process }
    throw 'unexpected CIM query'
}
function Invoke-CimMethod { return @{ReturnValue=0;Sid=$owner} }
function Get-WmiObject($Namespace, $Class) {
    if ($Class -eq '__NAMESPACE') { return @{Name='ComputerManagement16'} }
    return $items
}
function Check-Revision($snapshot) {
    $script:evidence = @{state=$snapshot;guard=$guard}
    throw 'accepted'
}
function Test-Host([scriptblock]$change, [scriptblock]$body) {
    $p = @{instance='MSSQLSERVER';id='MSSQL16.MSSQLSERVER';service='MSSQLSERVER';engine=$true}
    $hive = @{}
    $hive | Add-Member ScriptMethod OpenSubKey {
        param($name,$write)
        if (!$name.EndsWith('\Cluster')) { return $this }
    }
    $values = @{MSSQLSERVER=$p.id;Edition='Developer';Version='16.0.1000.1';
                Certificate='';ForceEncryption=0;ForceStrictEncryption=0}
    $types = @{Certificate='String';ForceEncryption='DWord';ForceStrictEncryption='DWord'}
    $hive | Add-Member ScriptMethod GetValue { param($name,$fallback)
        if ($values.ContainsKey($name)) { return $values[$name] }; return $fallback
    }
    $hive | Add-Member ScriptMethod GetValueNames { return $values.Keys }
    $hive | Add-Member ScriptMethod GetValueKind { param($name) return $types[$name] }
    $service = @{Name=$p.service;StartName='LocalSystem';ProcessId=123;State='Running';
                 StartMode='Auto';PathName='fake-engine'}
    $process = @{ProcessId=123;CreationDate=[datetime]'2026-01-01'}
    $owner = 'S-1-5-18'
    $items = @(@{ServiceName=$p.service;StartName='LocalSystem';ProcessId=123})
    . $change
    try { & $body } catch {
        if ($_.Exception.Message -eq 'accepted') { return $script:evidence }
        return $_.Exception.Message
    }
}
"""


@pytest.fixture(scope="module")
def native():
    if os.name != "nt":
        pytest.skip("Windows PowerShell required")
    engine = provider._ENGINE
    entry = "$hive = [Microsoft.Win32.RegistryKey]::OpenBaseKey('LocalMachine','Registry64')"
    assert engine.count(entry) == 1
    engine = engine.replace(entry, "")
    script = _DOUBLES + "\n$engine = {\n" + engine + "\n}\n"
    script += "$tls = { . $engine\n" + provider._TLS + "\n}\n"
    script += "$account = { . $engine\n" + provider._ACCOUNT + "\n}\n"
    script += r"""
@{
    valid = Test-Host {} $tls
    wrong_type = Test-Host { $types.ForceStrictEncryption='String' } $tls
    malformed = Test-Host { $values.Certificate='not-a-thumbprint' } $tls
    no_service = Test-Host { $service.StartName=' ' } $tls
    transitional = Test-Host { $service.State='Stop Pending' } $tls
    stopped = Test-Host { $service.State='Stopped'; $service.ProcessId=0 } $tls
    restarted = Test-Host { $process.CreationDate=$process.CreationDate.AddDays(1) } $tls
    upgraded = Test-Host { $values.Version='16.0.2000.1' } $tls
    account = Test-Host {} $account
    wrong_pid = Test-Host { $items[0].ProcessId=456 } $account
    duplicate = Test-Host { $items += $items[0] } $account
    inconsistent = Test-Host { $items[0].StartName='LocalService' } $account
    pending = Test-Host { $owner='S-1-5-19' } $account
    unknown = Test-Host { $owner=$null } $account
} | ConvertTo-Json -Depth 8 -Compress
"""
    exe = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    result = subprocess.run(
        [str(exe), "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True, timeout=30, check=True,
    )
    return json.loads(result.stdout)


@pytest.mark.parametrize("case,reason", [
    ("wrong_type", "registry"), ("malformed", "registry"), ("no_service", "service"),
    ("transitional", "service"), ("inconsistent", "provider"),
    ("wrong_pid", "provider"), ("duplicate", "provider"),
])
def test_invalid_prerequisites_fail_before_revision(native, case, reason):
    assert native["valid"]["state"]["account"] == "LocalSystem"
    assert native["account"]["state"]["account"] == "LocalSystem"
    assert native[case] == reason


@pytest.mark.parametrize("case", ["restarted", "upgraded"])
def test_revision_detects_prerequisite_drift(native, case):
    assert native[case]["guard"] != native["valid"]["guard"]


def test_effective_account_evidence(native):
    assert native["account"]["state"]["restart_pending"] is False
    assert native["pending"]["state"]["restart_pending"] is True
    assert native["unknown"]["state"]["restart_pending"] is None
    assert native["stopped"]["state"]["service_state"] == "Stopped"


@pytest.mark.parametrize("kind,case", [("tls", "valid"), ("account", "pending")])
def test_guarded_snapshot_validation(native, kind, case):
    report = snapshot(native[case]["state"])
    report["guard"] = json.dumps(native[case]["guard"])
    assert provider._valid_snapshot(kind, report)
    assert not provider._valid_snapshot(kind, dict(report, guard=""))
    report["state"] = dict(report["state"], service_state="Unknown")
    assert not provider._valid_snapshot(kind, report)


@pytest.mark.parametrize("pending", [True, False, None])
def test_unchanged_account_keeps_runtime_evidence(rpc, pending):
    rpc.return_value = snapshot(dict(ACCOUNT, service_state="Running", restart_pending=pending))
    info = host.service_account_info()
    assert info["restart_pending"] is pending
    result = service.managed("DatabaseEngine", TARGET)
    assert result["result"] is True and result["changes"] == {}
    assert result.get("restart_required", False) is (pending is True)
    assert ("differs" if pending else "matches" if pending is False else "unknown") in result["comment"]
    assert rpc.call_count == 2


def test_tls_does_not_infer_effective_binding_from_registry(rpc):
    running = dict(TLS, service_state="Running")
    rpc.return_value = snapshot(running)
    assert host.secure_connection_info()["restart_pending"] is None
    noop = host.manage_secure_connection(thumbprint=TLS["thumbprint"], test=True)
    assert noop["restart_pending"] is None and noop["changes"] == {}
    assert "unknown" in noop["comment"]
    rpc.side_effect = [snapshot(dict(running, thumbprint="")), {"written": True}, snapshot(running)]
    applied = host.manage_secure_connection(thumbprint=TLS["thumbprint"], confirm=True)
    assert applied["restart_required"] is applied["restart_pending"] is True


def test_stopped_engine_needs_start_not_restart(rpc):
    stopped = dict(TLS, service_state="Stopped")
    rpc.side_effect = [snapshot(dict(stopped, thumbprint="")), {"written": True}, snapshot(stopped)]
    result = host.manage_secure_connection(thumbprint=TLS["thumbprint"], confirm=True)
    assert "restart_required" not in result and "next start" in result["comment"]


def test_guard_mismatch_is_not_success(rpc):
    rpc.side_effect = [dict(snapshot(dict(TLS, thumbprint="")), guard="one"), {"written": True},
                       dict(snapshot(TLS), guard="two")]
    result = host.manage_secure_connection(thumbprint=TLS["thumbprint"], confirm=True)
    assert result["result"] is False and result["changes"] == {} and result["status"] == "uncertain" and result["acknowledged"] is True
    assert rpc.call_count == 3


# Use the actual stdin protocol, revision gate and setters, replacing every
# external resource with in-memory PowerShell objects. Never open a key file.
_WRITE_DOUBLES = r"""
$script:granted=$false
function Test-Admin { return $true }
function Get-KeyAccess {
    $acl = @{Sddl='old'}
    $acl | Add-Member ScriptMethod AddAccessRule { param($rule) }
    return @{allowed=$script:granted;path='fake-key';acl=$acl;
             sid=[Security.Principal.SecurityIdentifier]::new('S-1-5-18')}
}
function Set-Acl { $script:granted=$true }
$hive | Add-Member ScriptMethod SetValue {
    param($name,$value,$kind)
    if ($p.scenario -eq 'fail') { throw 'registry failure' }
    if ($name -eq 'ForceEncryption' -and $p.scenario -eq 'before') { throw 'refused' }
    $values[$name] = $value
    if ($name -eq 'ForceEncryption' -and $p.scenario -eq 'after') { throw 'uncertain' }
    if ($name -eq 'Certificate') {
        if ($p.scenario -eq 'strict') { $values.ForceStrictEncryption=1 }
        if ($p.scenario -eq 'type') { $types.ForceStrictEncryption='String' }
        if ($p.scenario -eq 'service') { $service.StartName='LocalService' }
    }
}
$items[0] | Add-Member ScriptMethod SetServiceAccount {
    if ($p.scenario -eq 'invalid') { return @{ReturnValue=$false} }
    return @{ReturnValue=[uint32]0}
}
if ($p.write -and $p.scenario -in @('before','after')) {
    function Stop-Request($reason) {
        # Distinguish an intact configuration pair from a torn rollback.
        $expected = if ($p.scenario -eq 'before') { 0 } else { 1 }
        if ($values.ForceEncryption -ne $expected -or [int][bool]$values.Certificate -ne $expected) {
            $reason = 'changed'
        }
        @{error=$reason} | ConvertTo-Json -Compress
        exit 0
    }
}
if ($p.scenario -eq 'unstable' -or ($p.write -and $p.scenario -eq 'restart')) {
    $process.CreationDate=$process.CreationDate.AddDays(1)
}
"""


@pytest.fixture
def isolated(monkeypatch):
    if os.name != "nt":
        pytest.skip("Windows PowerShell required")
    start = _DOUBLES.index("function Get-CimInstance")
    functions = _DOUBLES[start:_DOUBLES.index("function Check-Revision")]
    setup = _DOUBLES[_DOUBLES.index("    $hive ="): _DOUBLES.index("    . $change")]
    engine = provider._ENGINE
    entry = "$hive = [Microsoft.Win32.RegistryKey]::OpenBaseKey('LocalMachine','Registry64')"
    assert engine.count(entry) == 1
    code = functions + setup + engine.replace(entry, "") + _WRITE_DOUBLES
    scripts = {"tls": code + provider._TLS, "account": code + provider._ACCOUNT}
    monkeypatch.setattr(provider, "_SCRIPTS", scripts)
    return dict(instance=SQL, id="MSSQL16.MSSQLSERVER", service=SQL, engine=True)


@pytest.mark.parametrize("scenario", ["ok", "restart", "strict", "type", "service", "fail"])
def test_tls_setters_do_not_continue_through_drift(isolated, scenario):
    request = dict(isolated, scenario=scenario, thumbprint="a" * 40,
                   grant_key_read=True, force_encryption=True)
    initial = provider.run("tls", request)
    assert initial["state"]["key_read"] is False
    if scenario == "ok":
        assert provider.run("tls", request, revision=initial["revision"]) == {"written": True}
    else:
        with pytest.raises(provider.ProviderError) as failure:
            provider.run("tls", request, revision=initial["revision"])
        if scenario == "restart":
            assert "changed" in str(failure.value)
        else:
            assert failure.value.key_granted is True


@pytest.mark.parametrize("scenario", ["ok", "invalid"])
def test_wmi_requires_numeric_success(isolated, scenario):
    request = dict(isolated, scenario=scenario, account=TARGET)
    initial = provider.run("account", request)
    if scenario == "ok":
        assert provider.run("account", request, revision=initial["revision"]) == {"written": True}
    else:
        with pytest.raises(provider.ProviderError):
            provider.run("account", request, revision=initial["revision"])


@pytest.mark.parametrize("reply", [b'{"written":true,"failed":true}', b'{"written":false,"written":true}'])
def test_ambiguous_write_response_is_not_confirmation(monkeypatch, reply):
    monkeypatch.setattr(provider, "require_windows", lambda: None)
    monkeypatch.setenv("SystemRoot", "unused")
    process = subprocess.CompletedProcess([], 0, stdout=reply)
    monkeypatch.setattr(subprocess, "run", Mock(return_value=process))
    with pytest.raises(provider.ProviderError):
        provider.run("tls", {}, revision="old")


def test_failed_binding_reports_only_verified_acl_progress(rpc):
    error = provider.ProviderError("Registry rejected change")
    error.key_granted = True
    rpc.side_effect = [snapshot(dict(TLS, key_read=False, thumbprint="")), error]
    result = host.manage_secure_connection(
        thumbprint=TLS["thumbprint"], grant_key_read=True, confirm=True,
    )
    assert result["result"] is False
    assert result["changes"] == {"key_read": {"old": False, "new": True}}
    assert rpc.call_count == 2


@pytest.mark.parametrize("options", [
    {"ensure": "absent", "allow_disable": True, "thumbprint": 0},
    {"ensure": "absent", "allow_disable": True, "dns_names": False},
    {"thumbprint": "a" * 40, "allow_disable": "false"},
    {"thumbprint": "a" * 40, "dns_names": ["a..example"]},
])
def test_unsupported_tls_options_never_reach_provider(rpc, options):
    rpc.return_value = snapshot(TLS)
    assert host.manage_secure_connection(test=True, **options)["result"] is False
    rpc.assert_not_called()


@pytest.mark.parametrize("field,value", [("key_read", None), ("strict", 0), ("force_encryption", 1)])
def test_incomplete_preflight_is_not_safe_to_change(rpc, field, value):
    rpc.return_value = snapshot(dict(TLS, **{field: value}))
    result = host.manage_secure_connection(thumbprint=TLS["thumbprint"], grant_key_read=True, test=True)
    assert result["result"] is False and result["changes"] == {}
    rpc.assert_called_once()


def test_unverified_write_is_not_reported_as_completed(rpc):
    rpc.side_effect = [snapshot(dict(TLS, thumbprint="")), {"written": False}, snapshot(TLS)]
    result = host.manage_secure_connection(thumbprint=TLS["thumbprint"], confirm=True)
    assert result["result"] is False and result["changes"] == {}
    assert rpc.call_count == 2


@pytest.mark.parametrize("scenario", ["before", "after"])
def test_force_failure_never_unbinds_an_already_forced_certificate(isolated, scenario):
    request = dict(isolated, scenario=scenario, thumbprint="a" * 40,
                   grant_key_read=True, force_encryption=True)
    initial = provider.run("tls", request)
    with pytest.raises(provider.ProviderError) as failure:
        provider.run("tls", request, revision=initial["revision"])
    assert str(failure.value) == provider._ERRORS["registry"]


@pytest.mark.parametrize("kind", ["tls", "account"])
def test_restart_during_preflight_cannot_produce_a_noop(isolated, kind):
    with pytest.raises(provider.ProviderError, match="changed"):
        provider.run(kind, dict(isolated, scenario="unstable"))
