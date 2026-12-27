"""Read-only local Windows SQL Server failover cluster instance (FCI) checks."""

from saltext.mssql.utils import _fci
from saltext.mssql.utils._platform import is_windows as _is_windows

__virtualname__ = "win_mssql_fci"


def __virtual__():
    if not _is_windows():
        return False, "win_mssql_fci requires a Windows Minion"
    return __virtualname__


def owner(instance_name="MSSQLSERVER"):
    """Check local FCI ownership without opening SQL or contacting an owner.

    Return is_local_owner for an online engine and group on a single node.
    Unknown ownership returns result=False and is_local_owner=None, not a
    passive verdict. Only a bare local instance name is accepted.

    CLI Example:

    .. code-block:: bash

        salt 'sql-node-a' win_mssql_fci.owner instance_name=ERP
    """
    return _fci.inspect_owner(instance_name)


def service_preflight(instance_name="MSSQLSERVER"):
    """Check local FCI ownership around a read of the engine service status.

    Return result=True only for consistent online local ownership and a
    running Database Engine. Passive or unknown ownership fails before SCM.
    Both snapshots must identify the same engine and online group by ID,
    with matching group membership and online direct dependencies. Only a
    flat AND expression with one matching Network Name is supported. Missing
    or conflicting scope fails closed, without returning provider metadata.
    This is not authorization: control_supported and changed are always
    False. No restart, failover or remote service operation is available.

    CLI Example:

    .. code-block:: bash

        salt 'sql-node-a' win_mssql_fci.service_preflight instance_name=ERP
    """
    return _fci.inspect_owner(instance_name, service=True)
