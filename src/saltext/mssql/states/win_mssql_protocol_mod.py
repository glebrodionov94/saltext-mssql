"""Idempotent states for local SQL Server network protocols."""
from saltext.mssql.utils import _instance_state
__virtualname__ = "win_mssql_protocol"

def __virtual__():
    if "win_mssql_windows.set_protocol" not in __salt__:
        return False, "The win_mssql_windows execution module is not available"
    return __virtualname__

def managed(protocol, enabled, instance_name="MSSQLSERVER", name=None):
    """Manage standalone SQL protocol settings; name is only the Salt label.

    Preview returns None for changes and True on no-op. Select tcp,
    named_pipes or shared_memory and pass a literal boolean enabled.
    Restart separately after verification.

    .. code-block:: yaml

        erp-network:
          win_mssql_protocol.managed:
            - instance_name: ERP
            - enabled: true
            - protocol: tcp
    """
    return _instance_state.apply(
        protocol if name is None else name, __salt__["win_mssql_windows.set_protocol"], __opts__,
        instance_name=instance_name, protocol=protocol, enabled=enabled,
    )
