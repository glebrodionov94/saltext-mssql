"""Idempotent state for local SQL Server TCP/IP configuration."""
from __future__ import annotations
__virtualname__ = "win_mssql_protocol_tcpip"

def __virtual__():
    if "win_mssql_windows.protocol_info" not in __salt__:
        return False, "The win_mssql_windows execution module is not available"
    return __virtualname__

def managed(enabled=None, port=None, dynamic_ports=None, instance_name="MSSQLSERVER"):
    ret = {"name": instance_name, "result": True, "changes": {}, "comment": ""}
    try:
        current = __salt__["win_mssql_windows.protocol_info"](instance_name)
        if not current.get("result"):
            ret.update(result=False, comment=current.get("error", "Unable to inspect TCP/IP settings"))
            return ret
        tcp = current.get("protocols", {}).get("tcp", {})
        ip_all = tcp.get("ip_all", {})
        changes = {}
        if enabled is not None and bool(tcp.get("enabled")) != bool(enabled):
            changes["enabled"] = {"old": bool(tcp.get("enabled")), "new": bool(enabled)}
        if port is not None and str(ip_all.get("tcp_port", "")) != str(port):
            changes["tcp_port"] = {"old": ip_all.get("tcp_port"), "new": str(port)}
        if dynamic_ports is not None and str(ip_all.get("dynamic_ports", "")) != str(dynamic_ports):
            changes["dynamic_ports"] = {"old": ip_all.get("dynamic_ports"), "new": str(dynamic_ports)}
        if not changes:
            ret["comment"] = "SQL Server TCP/IP settings are already in the desired state"
            return ret
        changes["restart_required"] = True
        if __opts__.get("test"):
            ret.update(result=None, changes=changes, comment="SQL Server TCP/IP settings would be updated")
            return ret
        if enabled is not None and "enabled" in changes:
            result = __salt__["win_mssql_windows.set_protocol"](
                "tcp", bool(enabled), instance_name=instance_name, confirm=True
            )
            if not result.get("result"):
                ret.update(result=False, comment=result.get("error", "Unable to change TCP/IP state"))
                return ret
        if port is not None or dynamic_ports is not None:
            result = __salt__["win_mssql_windows.set_tcp_port"](
                port=port, dynamic_ports=dynamic_ports, instance_name=instance_name, confirm=True
            )
            if not result.get("result"):
                ret.update(result=False, comment=result.get("error", "Unable to change TCP/IP port"))
                return ret
        ret.update(changes=changes, comment="TCP/IP registry settings updated; SQL Server restart required")
        return ret
    except Exception as exc:
        ret.update(result=False, comment=str(exc))
        return ret
