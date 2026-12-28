"""Local SCM operations on registered standalone report servers only."""

import json
import os
import subprocess
import time
from contextlib import ExitStack

from saltext.mssql.utils import _operation
from saltext.mssql.utils import _rs_ops_provider as local
from saltext.mssql.utils import _rs_web_provider as cim


class _Refusal(Exception):
    """Only constant, operator-safe messages."""


def _check_time(deadline):
    if time.monotonic() >= deadline:
        raise _Refusal("Time limit reached; inspect the local service before retrying")


def _wait(scm, handle, target, pending, deadline):
    while True:
        status = scm.QueryServiceStatus(handle)[1]
        _check_time(deadline)
        if status == target:
            return
        if status != pending:
            raise _Refusal("Unexpected SCM readback; inspect the local service")
        time.sleep(min(0.25, max(0, deadline - time.monotonic())))
        _check_time(deadline)


def _preflight(scm, manager, handle, stop, start, deadline):
    config = scm.QueryServiceConfig(handle)
    if config[0] != scm.SERVICE_WIN32_OWN_PROCESS:
        raise _Refusal("Expected a standalone Windows service")
    if start:
        if config[1] not in (2, 3):  # auto or demand start
            raise _Refusal("Service must allow startup; no startup mode changes are made")
        dependencies = config[6]
        if dependencies is not None:
            if not isinstance(dependencies, (tuple, list)) or len(dependencies) > 64:
                raise _Refusal("Check the service dependencies")
            for name in dependencies:
                _check_time(deadline)
                if not name or name.startswith("+"):
                    raise _Refusal("Service dependency groups are unsupported")
                dep = scm.OpenService(manager, name, scm.SERVICE_QUERY_STATUS)
                try:
                    if scm.QueryServiceStatus(dep)[1] != 4:
                        raise _Refusal("Required services must already be running")
                finally:
                    scm.CloseServiceHandle(dep)
    if stop and scm.EnumDependentServices(handle, scm.SERVICE_ACTIVE) not in ((), []):
        raise _Refusal("Refusing to stop a service with active dependents")
    current = scm.QueryServiceStatus(handle)
    if current[1] != (4 if stop else 1):
        raise _Refusal("SCM status changed; inspect the service")
    if stop and not current[2] & scm.SERVICE_ACCEPT_STOP:
        raise _Refusal("Service does not accept a stop request")
    _check_time(deadline)


def control(name, status, timeout, confirm, test, restart=False):
    if type(timeout) is not int or not 1 <= timeout <= 300:
        return _operation.outcome("failed", "Specify an integer timeout of 1-300 seconds")
    if type(test) is not bool or type(confirm) is not bool:
        return _operation.outcome("failed", "Use boolean test and confirm flags")
    if status not in ("running", "stopped"):
        return _operation.outcome("failed", "Unsupported status")
    stop = restart or status == "stopped"
    start = status == "running"
    if stop and not confirm:
        return _operation.outcome("failed", "Disruptive service control requires confirm=True")
    deadline = time.monotonic() + timeout
    failure = "failed"
    try:
        info = local.registration(name)
        if not info["installed"] or info["status"] not in ("running", "stopped"):
            raise _Refusal("Require a registered, running or stopped SSRS or PBIRS service")
        if restart and info["status"] != "running":
            raise _Refusal("Restart requires an already running report service")
        if info["status"] == status and not restart:
            return _operation.outcome("noop", "Report service already in the requested state")
        changes = {"status": {"old": info["status"], "new": status}}
        if restart:
            changes = {"restart": True}
        import win32service as scm

        with ExitStack() as stack:
            manager = scm.OpenSCManager(None, None, scm.SC_MANAGER_CONNECT)
            stack.callback(scm.CloseServiceHandle, manager)
            rights = scm.SERVICE_QUERY_STATUS | scm.SERVICE_QUERY_CONFIG
            if start:
                rights |= scm.SERVICE_START
            if stop:
                rights |= scm.SERVICE_STOP | scm.SERVICE_ENUMERATE_DEPENDENTS
            handle = scm.OpenService(manager, info["service"], rights)
            stack.callback(scm.CloseServiceHandle, handle)
            _preflight(scm, manager, handle, stop, start, deadline)
            if test:
                return _operation.outcome("planned", "Report service would change", changes)
            failure = "uncertain"
            if stop:
                scm.ControlService(handle, scm.SERVICE_CONTROL_STOP)
                _wait(scm, handle, 1, 3, deadline)
            if start:
                try:
                    if restart:
                        _preflight(scm, manager, handle, False, True, deadline)
                    scm.StartService(handle, None)
                    _wait(scm, handle, 4, 2, deadline)
                except Exception:
                    if restart:
                        return _operation.outcome(
                            "partial",
                            "Restart incomplete; last verified stopped, inspect SCM",
                            {"status": {"old": "running", "new": "stopped"}},
                        )
                    raise
        return _operation.outcome("applied", "Verified report service status", changes)
    except _Refusal as exc:
        return _operation.outcome(failure, str(exc))
    except Exception:
        return _operation.outcome(
            failure, "Inspect local SSRS/PBIRS registration, SCM rights and status before retrying"
        )


_WEB_FIELDS = ["IsInitialized", "IsWindowsServiceEnabled", "IsWebServiceEnabled"]
_WEB_GUARD = r"""
$principal = [Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
if (!$principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { exit 1 }
if ($c.IsInitialized -isnot [bool] -or !$c.IsInitialized -or
    $c.IsWindowsServiceEnabled -isnot [bool] -or !$c.IsWindowsServiceEnabled -or
    $c.IsWebServiceEnabled -isnot [bool]) { exit 1 }
"""
_WEB_SET = r"""
if ($request.enabled -isnot [bool] -or $c.IsWebServiceEnabled -eq $request.enabled) { exit 1 }
$service = if ($request.product -eq 'SSRS') { 'SQLServerReportingServices' } else { 'PowerBIReportServer' }
if ((Get-Service -Name $service).Status -ne 'Running') { exit 1 }
$argsMap = @{
    EnableWindowsService = $c.IsWindowsServiceEnabled
    EnableWebService = $request.enabled
    EnableReportManager = $request.enabled
}
$r = Invoke-CimMethod -InputObject $c -MethodName SetServiceState -Arguments $argsMap
if (($r.HRESULT -isnot [int] -and $r.HRESULT -isnot [uint32]) -or $r.HRESULT -ne 0) { exit 1 }
if ($null -ne $r.ReturnValue -and $r.ReturnValue -ne 0) { exit 1 }
"""


def _web_status(name):
    return cim.read(
        name, _WEB_FIELDS, _WEB_GUARD + "ConvertTo-Json -InputObject $c.IsWebServiceEnabled"
    )


def _set_web(name, enabled):
    executable = os.path.join(
        os.environ["SystemRoot"], "System32", "WindowsPowerShell", "v1.0", "powershell.exe"
    )
    request = {"product": name, "properties": _WEB_FIELDS, "enabled": enabled}
    subprocess.run(
        [
            executable,
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            cim._HEADER + _WEB_GUARD + _WEB_SET,
        ],
        input=json.dumps(request).encode("ascii"),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=45,
        check=True,
    )


def web(name, enabled, confirm, test):
    if type(enabled) is not bool or type(test) is not bool or confirm is not True:
        return _operation.outcome("failed", "Specify boolean enabled and test flags and confirm=True")
    failure = "failed"
    try:
        info = local.registration(name)
        if not info["installed"] or info["status"] != "running":
            return _operation.outcome("failed", "Require a running local SSRS or PBIRS Windows service")
        name = info["name"]
        old = _web_status(name)
        if type(old) is not bool:
            return _operation.outcome("failed", "Invalid report web service state")
        if old is enabled:
            return _operation.outcome("noop", "Report web service already in the requested state")
        changes = {"web_enabled": {"old": old, "new": enabled}}
        if test:
            return _operation.outcome("planned", "Report web service setting would change", changes)
        failure = "uncertain"
        _set_web(name, enabled)
        if _web_status(name) is not enabled or local.registration(name) != info:
            return _operation.outcome(failure, "Inspect report web and Windows services; verification failed")
        return _operation.outcome("applied", "Verified report web setting and running Windows service", changes)
    except Exception:
        return _operation.outcome(failure, "Inspect native CIM v14+, local admin rights and both service states")
