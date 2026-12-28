"""Local Windows service and SQL Server protocol management."""
from __future__ import annotations

import re
import subprocess
import time

from saltext.mssql.utils import _network
from saltext.mssql.utils._discovery import discover_instances, service_code as _service_code
from saltext.mssql.utils._platform import is_windows, require_windows


__virtualname__ = "win_mssql_windows"

def __virtual__():
    if not is_windows():
        return False, "win_mssql_windows is supported only on Windows Minions"
    return __virtualname__

def _instance(instance_name):
    if not isinstance(instance_name, str) or not instance_name:
        raise ValueError("Invalid SQL instance name")
    matches = [item for item in discover_instances()
               if item["name"].casefold() == instance_name.casefold()]
    if len(matches) != 1:
        raise ValueError("Expected one local SQL instance")
    return matches[0]

def _protocol_path(instance_name, protocol):
    return _protocol_registry_path(_instance(instance_name)["instance_id"], protocol)


def _protocol_registry_path(instance_id, protocol):
    root = rf"SOFTWARE\Microsoft\Microsoft SQL Server\{instance_id}\MSSQLServer\SuperSocketNetLib"
    names = {"tcp": "Tcp", "named_pipes": "Np", "shared_memory": "Sm"}
    if protocol not in names:
        raise ValueError("protocol must be tcp, named_pipes, or shared_memory")
    return root + "\\" + names[protocol]

def protocol_info(instance_name="MSSQLSERVER"):
    """Read local SQL Server network protocol flags and IPAll port strings.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_windows.protocol_info instance_name=ERP
    """
    require_windows()
    import winreg
    result = {}
    access = winreg.KEY_READ | getattr(winreg, "KEY_WOW64_64KEY", 0)
    try:
        instance_id = _instance(instance_name)["instance_id"]
        for name in ("tcp", "named_pipes", "shared_memory"):
            path = _protocol_registry_path(instance_id, name)
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path, 0, access) as key:
                enabled, _ = winreg.QueryValueEx(key, "Enabled")
                if type(enabled) is not int or enabled not in (0, 1):
                    raise ValueError
                result[name] = {"enabled": enabled == 1}
                if name == "tcp":
                    try:
                        with winreg.OpenKey(key, "IPAll", 0, access) as ip_all:
                            tcp_port, _ = winreg.QueryValueEx(ip_all, "TcpPort")
                            dynamic, _ = winreg.QueryValueEx(ip_all, "TcpDynamicPorts")
                        result[name]["ip_all"] = {
                            "tcp_port": str(tcp_port),
                            "dynamic_ports": str(dynamic),
                        }
                    except FileNotFoundError:
                        result[name]["ip_all"] = {}
        return {"result": True, "instance_name": instance_name, "protocols": result}
    except Exception:
        return {"result": False, "error": "Cannot read SQL protocol inventory"}

def _write(current, protocol, key, new):
    import winreg

    row = current["protocols"][protocol]
    path = _protocol_registry_path(current["instance_id"], protocol)
    flag = key == "enabled"
    if not flag:
        row = row["bindings"]["IPAll"]
        path += r"\IPAll"
    field = {"enabled": "Enabled", "tcp_port": "TcpPort", "dynamic_ports": "TcpDynamicPorts"}[key]
    kind = winreg.REG_DWORD if flag else winreg.REG_SZ
    access = winreg.KEY_READ | winreg.KEY_SET_VALUE | winreg.KEY_WOW64_64KEY
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path, 0, access) as handle:
        if winreg.QueryValueEx(handle, field) != (row[key], kind):
            raise RuntimeError
        winreg.SetValueEx(handle, field, 0, kind, int(new) if flag else new)
        if winreg.QueryValueEx(handle, field) != (new, kind):
            raise RuntimeError


def _manage(instance, protocol, enabled, port, dynamic, confirm, test):
    result = {"result": False, "changes": {}, "restart_required": False}
    if type(test) is not bool or type(confirm) is not bool or not (test or confirm):
        return dict(result, error="Use test=True or confirm=True")
    ports = port is not None or dynamic is not None
    if (protocol not in ("tcp", "named_pipes", "shared_memory")
            or (enabled is not None and type(enabled) is not bool)
            or (not ports and enabled is None)
            or (port is not None and (type(port) is not int or not 1 <= port <= 65535))
            or (dynamic is not None and (port is not None or not isinstance(dynamic, str)
                or not re.fullmatch(r"0|[1-9][0-9]{0,4}", dynamic) or int(dynamic) > 65535))):
        return dict(result, error="Expected a protocol, boolean flag or one valid IPAll port mode")
    try:
        current = _network.inventory(instance, standalone=True)
        row = current["protocols"][protocol]
        desired = {}
        if enabled is not None:
            desired["enabled"] = enabled
        if ports:
            if row["listen_on_all_ips"] is not True:
                return dict(result, error="IPAll requires ListenOnAllIPs enabled")
            if port is not None:
                desired.update(tcp_port=str(port), dynamic_ports="")
            else:
                assigned = row["bindings"]["IPAll"]["dynamic_ports"]
                desired.update(dynamic_ports=(assigned or "0") if dynamic == "0" else dynamic,
                               tcp_port="")
        plan = {}
        for key, new in desired.items():
            old = (row if key == "enabled" else row["bindings"]["IPAll"])[key]
            if old != new:
                plan[key] = {"old": old, "new": new}
        if test:
            result["changes"] = plan
        else:
            for key, delta in plan.items():
                if _network.inventory(instance, standalone=True) != current:
                    raise RuntimeError
                result["uncertain"] = True
                if not result["changes"]:
                    result["restart_required"] = None
                _write(current, protocol, key, delta["new"])
                target = row if key == "enabled" else row["bindings"]["IPAll"]
                target[key] = delta["new"]
                if _network.inventory(instance, standalone=True) != current:
                    raise RuntimeError
                result.pop("uncertain")
                result["changes"][key] = delta
                result["restart_required"] = True
        return dict(result, result=True, protocol=protocol, **desired, restart_required=bool(plan),
                    comment="Restart SQL Server separately to activate" if plan else "Already configured")
    except Exception:
        return dict(result, error="Cannot verify protocol configuration; inspect before retrying")


def set_protocol(protocol, enabled, instance_name="MSSQLSERVER", confirm=False, test=False):
    """Preview or verify one standalone protocol flag; no service restart.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_windows.set_protocol protocol=tcp enabled=True test=True
    """
    return _manage(instance_name, protocol, enabled, None, None, confirm, test)


def set_tcp_port(port=None, dynamic_ports=None, instance_name="MSSQLSERVER", confirm=False,
                 test=False, enabled=None):
    """Plan or verify TCP enabled and/or one IPAll mode on a standalone instance.

    Static port: int 1..65535. Dynamic: decimal string 0..65535; '0' preserves
    an assigned port. Failure changes contain only verified steps. No restart.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_windows.set_tcp_port port=1433 test=True
    """
    return _manage(instance_name, "tcp", enabled, port, dynamic_ports, confirm, test)


def service_status(instance_name="MSSQLSERVER"):
    """Return a stable numeric SCM state; pending, paused and unknown fail closed.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_windows.service_status instance_name=ERP
    """
    try:
        require_windows()
        service = _instance(instance_name)["service_name"]
        code = _service_code(service)
        if type(code) is not int or code not in (1, 4):
            return {"result": False, "service": service, "error": "Service state is not stable"}
        return {"result": True, "service": service, "state_code": code,
                "state": "running" if code == 4 else "stopped"}
    except Exception:
        return {"result": False, "error": "Unable to query SQL Server service status"}


def service_control(instance_name="MSSQLSERVER", action="restart", confirm=False, timeout=60):
    """Control a stable SQL service immediately; restart is a one-shot operation.

    Output lists attempted commands ([] on no-op); confirmed lists verified
    steps on failure. Check SCM before retrying. Timeout is in seconds.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_windows.service_control instance_name=ERP action=start confirm=True
    """
    if confirm is not True:
        return {"result": False, "error": "Service control requires confirm=True"}
    if action not in ("start", "stop", "restart") or type(timeout) is not int or timeout < 1:
        return {"result": False, "error": "Expected start, stop or restart and a positive timeout"}
    initial = service_status(instance_name)
    if initial.get("result") is not True:
        return initial
    current = initial.get("state")
    code = initial.get("state_code")
    if (type(code) is not int or (current, code) not in (("running", 4), ("stopped", 1))
            or not initial.get("service")):
        return {"result": False, "error": "Cannot establish stable SQL service state"}
    service = initial["service"]
    output, confirmed = [], []
    deadline = time.monotonic() + timeout
    steps = []
    if current == "running" and action in ("stop", "restart"):
        steps.append(("stop", 1, 3))
    if action == "restart" or (action == "start" and current == "stopped"):
        steps.append(("start", 4, 2))
    try:
        for command, expected, pending in steps:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError
            output.append(command)
            result = subprocess.run(["sc.exe", command, service], capture_output=True,
                                    timeout=remaining, check=False)
            if result.returncode != 0:
                raise RuntimeError
            while True:
                code = _service_code(service)
                if type(code) is not int or code not in (expected, pending):
                    raise RuntimeError
                if code == expected:
                    confirmed.append(command)
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError
                time.sleep(min(1, remaining))
        return {"result": True, "service": service, "action": action, "output": output}
    except (TimeoutError, subprocess.TimeoutExpired):
        error = "SQL Server service control timed out"
    except Exception:
        error = "SQL Server service control failed"
    return {"result": False, "service": service, "output": output, "confirmed": confirmed,
            "error": error}
