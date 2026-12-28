"""Local Windows service and SQL Server protocol management."""
from __future__ import annotations

import re
import subprocess
import time

from saltext.mssql.utils import _network
from saltext.mssql.utils import _operation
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

def protocol_info(instance_name="MSSQLSERVER", include_settings=False):
    """Return result, exists and item with protocol flags and IPAll strings.

    include_settings uses the standalone setter inventory. Each settings
    entry is reusable for its protocol. Unrepresentable ports stay in state.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_windows.protocol_info instance_name=ERP
    """
    if type(include_settings) is not bool:
        return {"result": False, "error": "include_settings must be boolean"}
    try:
        if include_settings:
            current = _network.inventory(instance_name, standalone=True)
            rows = current["protocols"]
            flags = {k: {"enabled": row["enabled"]} for k, row in rows.items()}
            tcp = rows["tcp"]
            ports = tcp["bindings"]["IPAll"]
            state = {k: dict(v) for k, v in flags.items()}
            state["tcp"].update(ip_all=ports, listen_on_all_ips=tcp["listen_on_all_ips"])
            item = {"id": {"instance_id": current["instance_id"]},
                    "scope": {"instance_name": current["instance_name"]},
                    "state": {"protocols": state}, "settings": flags}
            static, dynamic = ports["tcp_port"], ports["dynamic_ports"]
            if not tcp["listen_on_all_ips"] or bool(static) == bool(dynamic) or "," in static:
                item["metadata"] = {"omitted": {"ip_all": "Require listen-all and one port mode"}}
            elif static:
                flags["tcp"]["tcp_port"] = int(static)
            else:
                flags["tcp"]["dynamic_ports"] = "0"
        else:
            item = _read_protocols(instance_name)
        return {"result": True, "exists": True, "item": item}
    except Exception:
        return {"result": False, "error": "Cannot read SQL protocol inventory"}


def _read_protocols(instance_name):
    require_windows()
    import winreg

    result = {}
    access = winreg.KEY_READ | getattr(winreg, "KEY_WOW64_64KEY", 0)
    instance = _instance(instance_name)
    instance_id = instance["instance_id"]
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
    return {"id": {"instance_id": instance_id}, "scope": {"instance_name": instance["name"]},
            "state": {"protocols": result}}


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


def _manage(instance, protocol, settings, confirm, test):
    if type(test) is not bool or type(confirm) is not bool or not (test or confirm):
        return _operation.outcome("failed", "Use test=True or confirm=True",
                                  stage="authorization", code="confirmation_required")
    if (protocol not in ("tcp", "named_pipes", "shared_memory")
            or not isinstance(settings, dict) or not settings
            or settings.keys() - {"enabled", "tcp_port", "dynamic_ports"}
            or ("enabled" in settings and type(settings["enabled"]) is not bool)
            or ("tcp_port" in settings and (type(settings["tcp_port"]) is not int
                or not 1 <= settings["tcp_port"] <= 65535))
            or ("dynamic_ports" in settings and ("tcp_port" in settings
                or not isinstance(settings["dynamic_ports"], str)
                or not re.fullmatch(r"0|[1-9][0-9]{0,4}", settings["dynamic_ports"])
                or int(settings["dynamic_ports"]) > 65535))):
        return _operation.outcome("failed", "Expected a protocol, boolean flag or one valid IPAll port mode",
                                  stage="validation", code="invalid_settings")
    confirmed = {}
    meta = {"protocol": protocol, "restart_required": False}
    stage = "inventory"
    try:
        current = _network.inventory(instance, standalone=True)
        meta.update(instance_name=current["instance_name"], instance_id=current["instance_id"])
        row = current["protocols"][protocol]
        desired = {}
        if "enabled" in settings:
            desired["enabled"] = settings["enabled"]
        if settings.keys() & {"tcp_port", "dynamic_ports"}:
            if row["listen_on_all_ips"] is not True:
                return _operation.outcome("failed", "IPAll requires ListenOnAllIPs enabled",
                                          stage="plan", code="ipall_inactive", **meta)
            if "tcp_port" in settings:
                desired.update(tcp_port=str(settings["tcp_port"]), dynamic_ports="")
            else:
                assigned = row["bindings"]["IPAll"]["dynamic_ports"]
                dynamic = settings["dynamic_ports"]
                desired.update(dynamic_ports=(assigned or "0") if dynamic == "0" else dynamic,
                               tcp_port="")
        plan = {}
        for key, new in desired.items():
            old = (row if key == "enabled" else row["bindings"]["IPAll"])[key]
            if old != new:
                plan[key] = {"old": old, "new": new}
        if not plan:
            return _operation.outcome("noop", "Already configured", **meta)
        if test:
            return _operation.outcome("planned", "Restart SQL Server separately after apply", plan,
                                      restart_required_if_applied=True, **meta)
        for key, delta in plan.items():
            stage = "preflight"
            if _network.inventory(instance, standalone=True) != current:
                raise RuntimeError
            stage = "write_or_readback"
            _write(current, protocol, key, delta["new"])
            target = row if key == "enabled" else row["bindings"]["IPAll"]
            target[key] = delta["new"]
            if _network.inventory(instance, standalone=True) != current:
                raise RuntimeError
            confirmed[key] = delta
            meta["restart_required"] = True
        return _operation.outcome("applied", "Restart SQL Server separately to activate", confirmed, **meta)
    except Exception:
        status = "partial" if confirmed else "failed"
        if stage == "write_or_readback":
            status = "uncertain"
            if not confirmed:
                meta["restart_required"] = None
        return _operation.outcome(status, "Cannot verify protocol configuration; inspect before retrying",
                                  confirmed, code="protocol_verification_failed", stage=stage, **meta)


def set_protocol(protocol, enabled, instance_name="MSSQLSERVER", confirm=False, test=False):
    """Preview or verify one standalone protocol flag; no service restart.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_windows.set_protocol protocol=tcp enabled=True test=True
    """
    return _manage(instance_name, protocol, {"enabled": enabled}, confirm, test)


def set_tcp_port(settings, instance_name="MSSQLSERVER", confirm=False, test=False):
    """Plan or verify TCP enabled and/or one IPAll mode on a standalone instance.

    Use tcp_port (int 1..65535) or dynamic_ports (decimal string 0..65535); '0' preserves
    an assigned port. Failure changes contain only verified steps. No restart.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_windows.set_tcp_port 'settings={tcp_port: 1433}' test=True
    """
    return _manage(instance_name, "tcp", settings, confirm, test)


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
        return _operation.outcome("failed", "Service control requires confirm=True",
                                  code="confirmation_required", stage="authorization")
    if action not in ("start", "stop", "restart") or type(timeout) is not int or timeout < 1:
        return _operation.outcome("failed", "Expected start, stop or restart and a positive timeout",
                                  code="invalid_request", stage="validation")
    initial = service_status(instance_name)
    if initial.get("result") is not True:
        return _operation.outcome("failed", initial["error"], code="service_unavailable", stage="inventory")
    current = initial.get("state")
    code = initial.get("state_code")
    if (type(code) is not int or (current, code) not in (("running", 4), ("stopped", 1))
            or not initial.get("service")):
        return _operation.outcome("failed", "Cannot establish stable SQL service state",
                                  code="unstable_state", stage="inventory")
    service = initial["service"]
    output, confirmed = [], []
    meta = dict(service=service, output=output, confirmed=confirmed, action=action)
    stage = "dispatch"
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
            stage = "command"
            output.append(command)
            result = subprocess.run(["sc.exe", command, service], capture_output=True,
                                    timeout=remaining, check=False)
            if result.returncode != 0:
                stage = "refused"
                raise RuntimeError
            stage = "readback"
            while True:
                code = _service_code(service)
                if type(code) is not int or code not in (expected, pending):
                    raise RuntimeError
                if code == expected:
                    confirmed.append(command)
                    stage = "dispatch"
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError
                time.sleep(min(1, remaining))
        if not confirmed:
            return _operation.outcome("noop", "Service already in requested state", **meta)
        if action == "restart" and current == "running":
            delta = {"restart": {"action": "restart", "steps": list(confirmed)}}
        else:
            delta = {"state": {"old": current, "new": "running" if expected == 4 else "stopped"}}
        return _operation.outcome("applied", "SCM transition verified", delta, **meta)
    except (TimeoutError, subprocess.TimeoutExpired):
        error, code = "SQL Server service control timed out", "timeout"
    except Exception:
        error, code = "SQL Server service control failed", "service_control_failed"
    delta = {"state": {"old": current, "new": "stopped"}} if confirmed else {}
    status = "partial" if confirmed else "failed"
    if stage in ("command", "readback"):
        status = "uncertain"
    return _operation.outcome(status, error, delta, stage=stage, code=code, **meta)
