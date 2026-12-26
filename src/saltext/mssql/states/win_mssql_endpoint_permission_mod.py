"""Manage direct endpoint permissions on a local SQL Server instance."""

from saltext.mssql.utils._permission_state import permission_state as _apply

__virtualname__ = "win_mssql_endpoint_permission"


def __virtual__():
    if "win_mssql_permission.manage" not in __salt__:
        return False, "win_mssql_permission is unavailable"
    return __virtualname__


def present(name, principal, instance_name="MSSQLSERVER"):
    """Ensure a direct CONNECT grant on the named endpoint, retaining delegation."""
    return _apply(
        name,
        __salt__,
        __opts__,
        principal=principal,
        scope="endpoint",
        endpoint=name,
        instance_name=instance_name,
        permissions={"grant": ["CONNECT"]},
    )


def absent(name, principal, instance_name="MSSQLSERVER", allow_revoke=False, allow_cascade=False):
    """Remove a direct CONNECT grant. Never lift an explicit DENY."""
    return _apply(
        name,
        __salt__,
        __opts__,
        principal=principal,
        scope="endpoint",
        endpoint=name,
        instance_name=instance_name,
        permissions={"revoke": ["CONNECT"]},
        allow_revoke=allow_revoke,
        allow_cascade=allow_cascade,
    )
