"""Manage local SQL Server network settings without restarting the engine."""

__virtualname__ = "win_mssql_network"
_SET = "win_mssql_network.set_tcp_bindings"


def __virtual__():
    if _SET not in __salt__:
        return False, "The win_mssql_network execution module is not available"
    return __virtualname__


def tcp_bindings(name, bindings, instance_id, instance_name="MSSQLSERVER", confirm=False):
    """Manage existing active IPn groups with TCP enabled and ListenOnAllIPs off.

    Preview returns None for changes and True on a no-op. Set confirm to
    true only after reviewing the preview and arranging a separate restart.

    .. code-block:: yaml

        erp-tcp:
          win_mssql_network.tcp_bindings:
            - instance_name: ERP
            - instance_id: MSSQL15.ERP
            - bindings:
                IP2:
                  ip_address: 192.0.2.1
                  tcp_port: 51433
            - confirm: false
    """
    return _manage(name, _SET, "TCP bindings", bindings=bindings, instance_id=instance_id,
                   instance_name=instance_name, confirm=confirm)


def protocol_settings(name, settings, instance_id, instance_name="MSSQLSERVER", confirm=False):
    r"""Manage TCP keepalive or a local pipe name without enabling protocols.

    Preview returns None for changes and True on a no-op. Pin instance_id
    from info and set confirm to true only after reviewing the diff. Restart
    the engine separately. No automatic rollback or restart.

    .. code-block:: yaml

        erp-network:
          win_mssql_network.protocol_settings:
            - instance_name: ERP
            - instance_id: MSSQL15.ERP
            - settings:
                keep_alive_ms: 45000
                pipe_name: '\\.\pipe\ERP\query'
            - confirm: false
    """
    return _manage(name, "win_mssql_network.set_protocol_settings", "Protocol settings",
                   settings=settings, instance_id=instance_id, instance_name=instance_name,
                   confirm=confirm)


def _manage(name, function, subject, **kwargs):
    ret = {"name": name, "result": False, "changes": {},
           "comment": f"Cannot verify local {subject.lower()}"}
    try:
        test = __opts__.get("test", False)
        result = __salt__[function](test=test, **kwargs)
        for field in ("applied", "restart_required", "service_name", "planned_changes"):
            if field in result:
                ret[field] = result[field]
        if result.get("rollback"):
            ret["rollback"] = result["rollback"]
        if not result["result"]:
            ret["comment"] = result["error"]
        elif not result["changes"]:
            ret.update(result=True, comment=f"{subject} already match")
        elif test or result["applied"] is True:
            action = "would change" if test else "updated and verified"
            service = result["service_name"]
            ret.update(result=None if test else True, changes=result["changes"],
                       comment=f"{subject} {action}; restart {service} separately to activate")
    except Exception:
        return ret
    return ret
