"""Idempotent state for local SQL Server TCP/IP configuration."""
from saltext.mssql.utils import _network
__virtualname__ = "win_mssql_protocol_tcpip"

def __virtual__():
    if "win_mssql_windows.set_tcp_port" not in __salt__:
        return False, "The win_mssql_windows execution module is not available"
    return __virtualname__

def managed(name, settings, instance_name="MSSQLSERVER"):
    """Manage standalone SQL protocol settings; name is only the Salt label.

    Preview returns None for changes and True on no-op. Use one IPAll
    mode (integer tcp_port or decimal dynamic_ports string) for port changes.
    Restart separately after verification.

    .. code-block:: yaml

        erp-network:
          win_mssql_protocol_tcpip.managed:
            - instance_name: ERP
            - settings:
                enabled: true
                tcp_port: 1433
    """
    return _network.managed(
        name, __opts__, __salt__, "win_mssql_windows.set_tcp_port",
        instance_name=instance_name, settings=settings, confirm=__opts__.get("test", False) is False,
    )
