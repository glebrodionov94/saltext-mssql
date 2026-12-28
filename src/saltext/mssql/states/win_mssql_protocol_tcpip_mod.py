"""Idempotent state for local SQL Server TCP/IP configuration."""
from saltext.mssql.utils import _instance_state
__virtualname__ = "win_mssql_protocol_tcpip"

def __virtual__():
    if "win_mssql_windows.set_tcp_port" not in __salt__:
        return False, "The win_mssql_windows execution module is not available"
    return __virtualname__

def managed(enabled=None, port=None, dynamic_ports=None, instance_name="MSSQLSERVER", name=None):
    """Manage standalone SQL protocol settings; name is only the Salt label.

    Preview returns None for changes and True on no-op. Use one IPAll
    mode (integer port or decimal dynamic_ports string) for port changes.
    Restart separately after verification.

    .. code-block:: yaml

        erp-network:
          win_mssql_protocol_tcpip.managed:
            - instance_name: ERP
            - enabled: true
            - port: 1433
    """
    return _instance_state.apply(
        instance_name if name is None else name, __salt__["win_mssql_windows.set_tcp_port"], __opts__,
        instance_name=instance_name, enabled=enabled, port=port, dynamic_ports=dynamic_ports,
    )
