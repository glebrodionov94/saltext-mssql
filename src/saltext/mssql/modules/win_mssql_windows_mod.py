"""Local Windows service and SQL Server protocol management."""
from __future__ import annotations
import logging
import re
import subprocess
import time
from saltext.mssql.utils._discovery import discover_instances
from saltext.mssql.utils._platform import is_windows, require_windows

log = logging.getLogger(__name__)
__virtualname__ = "win_mssql_windows"

def __virtual__():
    if not is_windows():
        return False, "win_mssql_windows is supported only on Windows Minions"
    return __virtualname__

def _instance(instance_name):
    for item in discover_instances():
        if item["name"].casefold() == str(instance_name).casefold():
            return item
    raise ValueError(f"Local SQL Server instance {instance_name!r} was not discovered")

def _protocol_path(instance_name, protocol):
    return _protocol_registry_path(_instance(instance_name)["instance_id"], protocol)


def _protocol_registry_path(instance_id, protocol):
    root = rf"SOFTWARE\Microsoft\Microsoft SQL Server\{instance_id}\MSSQLServer\SuperSocketNetLib"
    names = {"tcp": "Tcp", "named_pipes": "Np", "shared_memory": "Sm"}
    if protocol not in names:
        raise ValueError("protocol must be tcp, named_pipes, or shared_memory")
    return root + "\\" + names[protocol]

def protocol_info(instance_name="MSSQLSERVER"):
    """Read local SQL Server network protocol registry settings."""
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
                result[name] = {"enabled": bool(enabled)}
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
    except Exception as exc:
        return {"result": False, "error": str(exc)}

def set_protocol(protocol, enabled, instance_name="MSSQLSERVER", confirm=False):
    """Enable or disable a local SQL Server protocol in the registry."""
    if confirm is not True:
        return {"result": False, "error": "Changing SQL Server protocols requires confirm=True"}
    require_windows()
    import winreg
    try:
        path = _protocol_path(instance_name, protocol)
        access = winreg.KEY_SET_VALUE | getattr(winreg, "KEY_WOW64_64KEY", 0)
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path, 0, access) as key:
            winreg.SetValueEx(key, "Enabled", 0, winreg.REG_DWORD, 1 if enabled else 0)
        return {"result": True, "protocol": protocol, "enabled": bool(enabled), "restart_required": True}
    except Exception as exc:
        return {"result": False, "error": str(exc)}

def set_tcp_port(port=None, dynamic_ports=None, instance_name="MSSQLSERVER", confirm=False):
    """Set TCP/IP IPAll static/dynamic port values; a SQL service restart is required."""
    if confirm is not True:
        return {"result": False, "error": "Changing TCP/IP ports requires confirm=True"}
    require_windows()
    import winreg
    try:
        if port is not None:
            port = int(port)
            if not 1 <= port <= 65535:
                raise ValueError("TCP port must be between 1 and 65535")
        if dynamic_ports is not None and not re.fullmatch(r"[0-9]*", str(dynamic_ports)):
            raise ValueError("dynamic_ports must be an empty string or numeric port")
        path = _protocol_path(instance_name, "tcp") + r"\IPAll"
        access = winreg.KEY_SET_VALUE | getattr(winreg, "KEY_WOW64_64KEY", 0)
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path, 0, access) as key:
            if port is not None:
                winreg.SetValueEx(key, "TcpPort", 0, winreg.REG_SZ, str(port))
                winreg.SetValueEx(key, "TcpDynamicPorts", 0, winreg.REG_SZ, "")
            elif dynamic_ports is not None:
                winreg.SetValueEx(key, "TcpDynamicPorts", 0, winreg.REG_SZ, str(dynamic_ports))
                winreg.SetValueEx(key, "TcpPort", 0, winreg.REG_SZ, "")
        return {"result": True, "tcp_port": port, "dynamic_ports": dynamic_ports, "restart_required": True}
    except Exception as exc:
        return {"result": False, "error": str(exc)}

def service_status(instance_name="MSSQLSERVER"):
    """Read the local SQL Server Windows service state using sc.exe."""
    require_windows()
    try:
        service = _instance(instance_name)["service_name"]
        result = subprocess.run(
            ["sc.exe", "query", service], capture_output=True, text=True,
            encoding="mbcs", errors="replace", timeout=15, check=False,
        )
        if result.returncode != 0:
            return {"result": False, "service": service, "error": "sc.exe query failed"}
        match = re.search(r"STATE\s*:\s*(\d+)", result.stdout, re.IGNORECASE)
        states = {1: "stopped", 2: "start_pending", 3: "stop_pending", 4: "running",
                  5: "continue_pending", 6: "pause_pending", 7: "paused"}
        code = int(match.group(1)) if match else None
        return {"result": True, "service": service, "state_code": code, "state": states.get(code, "unknown")}
    except Exception:
        return {"result": False, "error": "Unable to query SQL Server service status"}


def service_control(instance_name="MSSQLSERVER", action="restart", confirm=False, timeout=60):
    """Start, stop, or restart the local SQL Server service via Windows SCM.

    On success, output lists the commands issued, never their diagnostic text.
    """
    if confirm is not True:
        return {"result": False, "error": "Service control requires confirm=True"}
    require_windows()
    if action not in {"start", "stop", "restart"}:
        return {"result": False, "error": "action must be start, stop, or restart"}
    try:
        service = _instance(instance_name)["service_name"]
        deadline = time.monotonic() + max(5, int(timeout))
        outputs = []

        def run_sc(command):
            result = subprocess.run(
                ["sc.exe", command, service], capture_output=True, text=True,
                encoding="mbcs", errors="replace", timeout=max(5, int(timeout)), check=False,
            )
            outputs.append(command)
            if result.returncode != 0:
                state = service_status(instance_name).get("state")
                expected = "running" if command == "start" else "stopped"
                if state != expected:
                    raise RuntimeError(f"sc.exe {command} failed")

        def wait_for(expected):
            while time.monotonic() < deadline:
                state = service_status(instance_name)
                if state.get("result") and state.get("state") == expected:
                    return
                time.sleep(1)
            raise TimeoutError(f"SQL Server service did not reach state {expected!r} within timeout")

        state = service_status(instance_name)
        if not state.get("result"):
            return state
        current = state.get("state")
        if action == "restart":
            if current != "stopped":
                run_sc("stop")
                wait_for("stopped")
            run_sc("start")
            wait_for("running")
        elif action == "start":
            if current != "running":
                run_sc("start")
                wait_for("running")
        elif action == "stop":
            if current != "stopped":
                run_sc("stop")
                wait_for("stopped")
        return {"result": True, "service": service, "action": action, "output": outputs}
    except TimeoutError:
        return {"result": False, "error": "SQL Server service control timed out"}
    except Exception:
        return {"result": False, "error": f"SQL Server service {action} failed"}
