"""Manage direct database permissions on a local SQL Server instance."""

from saltext.mssql.utils._permission_state import permission_state as _apply

__virtualname__ = "win_mssql_database_permission"


def __virtual__():
    if "win_mssql_permission.manage" not in __salt__:
        return False, "win_mssql_permission is unavailable"
    return __virtualname__


def managed(
    name,
    database,
    permissions=None,
    instance_name="MSSQLSERVER",
    exclude=None,
    exact=False,
    allow_revoke=False,
    allow_cascade=False,
):
    """Apply selected permission groups to the named principal."""
    return _apply(
        name,
        __salt__,
        __opts__,
        principal=name,
        scope="database",
        database=database,
        permissions=permissions,
        instance_name=instance_name,
        exclude=exclude,
        exact=exact,
        allow_revoke=allow_revoke,
        allow_cascade=allow_cascade,
    )
