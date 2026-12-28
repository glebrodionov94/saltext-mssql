"""Manage local SQL Server network settings without restarting the engine."""

from saltext.mssql.utils import _network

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
    return _network.managed(name, __opts__, __salt__, _SET, bindings=bindings, instance_id=instance_id,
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
    return _network.managed(name, __opts__, __salt__, "win_mssql_network.set_protocol_settings",
                   settings=settings, instance_id=instance_id, instance_name=instance_name,
                   confirm=confirm)
