"""Idempotent states for local SQL Server database users."""
from __future__ import annotations

from saltext.mssql.utils import _security

__virtualname__ = "win_mssql_database_user"


def __virtual__():
    if "win_mssql_security.manage_principal" not in __salt__:
        return False, "The win_mssql_security execution module is not available"
    return __virtualname__


def present(name, database, login_name=None, default_schema=None, instance_name="MSSQLSERVER",
            allow_remap=False):
    """Manage explicit mapping and schema. Preview shows drift; repeats do nothing.

    With allow_remap=True, changing a Windows user or group login preserves
    the database principal name.

    .. code-block:: yaml

        app:
          win_mssql_database_user.present:
            - database: Lab
            - login_name: app
            - default_schema: dbo
    """
    return _security.state(__salt__, __opts__, name, "user", instance_name, database,
                           login_name=login_name, default_schema=default_schema,
                           allow_remap=allow_remap)


def absent(name, database, instance_name="MSSQLSERVER", allow_drop=False):
    """Preview a guarded drop. Missing principals are a no-op.

    .. code-block:: yaml

        retired:
          win_mssql_database_user.absent:
            - database: Lab
            - allow_drop: true
    """
    return _security.state(__salt__, __opts__, name, "user", instance_name, database,
                           absent=True, allow_drop=allow_drop)
