"""Exercise the actual PowerShell guards with in-process provider doubles only."""

import json
import os
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest

from saltext.mssql.modules import win_mssql_mod as core
from saltext.mssql.states import win_mssql_always_on_mod as service
from saltext.mssql.utils import _ha_service


_DOUBLES = r"""
$env:SALTEXT_LOCAL_SQL_INSTANCE = 'LAB'
$env:SALTEXT_HADR_CHANGE = '1'
if ($case -eq 'disable') { $env:SALTEXT_HADR_CHANGE = '0' }
if ($case -eq 'read') { $env:SALTEXT_HADR_CHANGE = 'read' }
$script:writes = 0
function Get-Service {
    $start = if ($case -in 'disabled','disable','read') { 'Disabled' } else { 'Automatic' }
    $state = if ($case -eq 'lost' -and $script:writes) { 'Stopped' } else { 'Running' }
    if ($case -eq 'stopped' -and $script:refreshed) { $state = 'Stopped' }
    $name = if ($case -eq 'wrong-service') { 'OtherSvc' } else { 'ClusSvc' }
    [pscustomobject]@{Name=$name;Status=$state;StartType=$start}
}
function Get-WmiObject($Namespace, $Class) {
    if ($Class -eq '__NAMESPACE') {
        [pscustomobject]@{Name='ComputerManagement16'}
        [pscustomobject]@{Name='ComputerManagement15'}
        return
    }
    $row = [pscustomobject]@{InstanceName='lab';HADRServiceEnabled=[uint32]0}
    if ($case -eq 'similar') { $row.InstanceName = 'L' + [char]173 + 'AB' }
    if ($case -eq 'invalid') { $row.HADRServiceEnabled = 'False' }
    if ($case -in 'stale','disable') { $row.HADRServiceEnabled = $true }
    $row | Add-Member ScriptMethod ChangeHADRService {
        $script:writes++
        $this.HADRServiceEnabled = $args[0]
        if ($case -eq 'bad-code') { return @{ReturnValue=$false} }
        return @{ReturnValue=[uint32]0}
    }
    $row | Add-Member ScriptMethod Get {
        $script:refreshed = $true
        if (!$script:writes) {
            if ($case -eq 'drift') { $this.HADRServiceEnabled = 1 }
            return
        }
        if ($case -eq 'swapped') { $this.InstanceName = 'OTHER' }
        if ($case -eq 'unchanged') { $this.HADRServiceEnabled = 0 }
        if ($case -eq 'unknown') { $this.HADRServiceEnabled = 2 }
    }
    if ($case -eq 'duplicate' -and $Namespace.EndsWith('16')) { $row }
    $row
}
"""


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell provider")
@pytest.mark.parametrize("case", [
    "ok", "read", "disable",
    "similar", "duplicate", "invalid", "stale", "disabled", "drift", "wrong-service", "stopped",
    "swapped", "unchanged", "unknown", "lost", "bad-code",
])
def test_provider(case):
    exe = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    script = _ha_service._SCRIPT
    start = script.index("$identity =")
    end = script.index("\n", script.index("$admin ="))
    script = script[:start] + "$admin = $true" + script[end:]
    command = (
        f"$case = '{case}'\n" + _DOUBLES + "\ntry {\n" + script
        + "\n} catch { 'refused' }\n'counts:' + $script:writes"
    )
    result = subprocess.run(
        [exe, "-NoProfile", "-NonInteractive", "-Command", command],
        capture_output=True, text=True, timeout=30, check=True,
    )
    lines = result.stdout.splitlines()
    if case in {"ok", "read", "disable"}:
        assert json.loads(lines[0]) == dict(configured=case == "ok", admin=True, cluster=case == "ok")
        assert lines[-1] == ("counts:0" if case == "read" else "counts:1")
    elif case in {"swapped", "unchanged", "unknown", "lost", "bad-code"}:
        assert lines == ["refused", "counts:1"]
    else:
        assert lines == ["refused", "counts:0"]


@pytest.fixture
def provider(monkeypatch):
    monkeypatch.setattr(core, "__pillar__", {}, raising=False)
    monkeypatch.setattr(core, "connect", Mock())
    monkeypatch.setattr(core._ha, "capabilities", Mock(return_value=dict(instance_name="LAB", hadr=0)))
    monkeypatch.setattr(service, "__opts__", {"test": False}, raising=False)
    monkeypatch.setattr(service, "__salt__", {"win_mssql.always_on": core.always_on}, raising=False)
    monkeypatch.setattr(_ha_service, "require_windows", lambda: None)
    monkeypatch.setenv("SystemRoot", r"C:\Windows")
    process = Mock()
    monkeypatch.setattr(subprocess, "run", process)
    return process


def _response(data):
    return subprocess.CompletedProcess([], 0, stdout=data)


@pytest.mark.parametrize("reply", [
    b'{"configured":false,"admin":true,"cluster":"False"}',
    b'{"configured":false,"admin":"False","cluster":true}',
    b'{"configured":false,"admin":true,"cluster":false,"cluster":true}',
    b'{"configured":null,"admin":true,"cluster":true}',
])
def test_invalid_observation_cannot_authorize_write(provider, reply):
    provider.side_effect = [
        _response(reply), _response(b'{"configured":true,"admin":true,"cluster":true}'),
    ]
    result = service.managed("activation", instance_name="lab")
    assert result["result"] is False and result["changes"] == {}
    provider.assert_called_once()


@pytest.mark.parametrize("reply", [
    _response(b'{"configured":true,"admin":true,"cluster":false}'),
    subprocess.TimeoutExpired(["powershell.exe", "private"], 60),
    subprocess.CompletedProcess([], 1, stderr=b"private"),
])
def test_uncertain_write_requires_inspection_not_replay(provider, reply):
    provider.side_effect = [
        _response(b'{"configured":false,"admin":true,"cluster":true}'), reply,
    ]
    result = service.managed("activation", instance_name="lab")
    assert result["result"] is False and result["changes"] == {}
    assert "Inspect" in result["comment"] and "private" not in result["comment"]
    assert [call.kwargs["env"]["SALTEXT_HADR_CHANGE"] for call in provider.call_args_list] == [
        "read", "1",
    ]
