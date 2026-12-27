"""Manage local SQL Server TCP bindings without restarting the engine."""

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
    ret = {"name": name, "result": False, "changes": {},
           "comment": "Cannot verify local TCP binding configuration"}
    try:
        test = __opts__.get("test", False)
        result = __salt__[_SET](bindings=bindings, instance_id=instance_id,
                                instance_name=instance_name, confirm=confirm, test=test)
        if result.get("rollback"):
            ret["rollback"] = result["rollback"]
        if not result["result"]:
            ret["comment"] = result["error"]
        elif not result["changes"]:
            ret.update(result=True, comment="TCP bindings already match")
        elif test or result["applied"] is True:
            action = "would change" if test else "updated and verified"
            service = result["service_name"]
            ret.update(result=None if test else True, changes=result["changes"],
                       comment=f"TCP bindings {action}; restart {service} separately to activate")
    except Exception:
        return ret
    return ret
