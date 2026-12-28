"""Inspect SQL Server database roles visible to the current connection."""

from saltext.mssql.utils._platform import is_windows

__virtualname__ = "win_mssql_database_role"


def __virtual__():
    if not is_windows():
        return False, "SQL Server principal inventory requires a Windows Minion"
    return __virtualname__


def list(database, instance_name="MSSQLSERVER", include_members=False, include_settings=False):
    """Return ``result`` and, on success, visible ``roles``.

    Set ``include_members=True`` to include visible direct members only.
    ``include_settings=True`` adds present options or None for incomplete metadata.
    An empty list does not prove that no database roles exist.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_database_role.list database=Sales instance_name=ERP include_members=True
    """
    return __salt__["win_mssql_security.database_role_list"](
        database=database, instance_name=instance_name, include_members=include_members,
        include_settings=include_settings,
    )


def info(name, database, instance_name="MSSQLSERVER", include_members=False, include_settings=False):
    """Return ``result`` and, on success, ``exists`` and ``role``.

    Set ``include_members=True`` to include visible direct members only.
    ``include_settings=True`` adds present options or None for incomplete metadata.
    Missing visibility and type conflicts return result=False.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_database_role.info name=Readers database=Sales instance_name=ERP include_members=True
    """
    return __salt__["win_mssql_security.database_role_info"](
        name, database=database, instance_name=instance_name, include_members=include_members,
        include_settings=include_settings,
    )
