"""Manage direct server permissions on a local SQL Server instance."""

from saltext.mssql.utils._permission_state import permission_state as _apply

__virtualname__ = "win_mssql_permission"


def __virtual__():
    if "win_mssql_permission.manage" not in __salt__:
        return False, "win_mssql_permission is unavailable"
    return __virtualname__


def managed(
    name,
    settings={},
    instance_name="MSSQLSERVER",
    exclude=None,
    exact=False,
    allow_revoke=False,
    allow_cascade=False,
):
    """Preview direct permissions or verify changes. Matching groups are a no-op.

    .. code-block:: yaml

        reporting_rights:
          win_mssql_permission.managed:
            - name: Reports
            - settings:
                grant: [VIEW SERVER STATE]
    """
    return _apply(
        name,
        __salt__,
        __opts__,
        principal=name,
        scope="server",
        permissions=settings,
        instance_name=instance_name,
        exclude=exclude,
        exact=exact,
        allow_revoke=allow_revoke,
        allow_cascade=allow_cascade,
    )
