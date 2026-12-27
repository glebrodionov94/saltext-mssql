"""Inspect SQL Server database users visible to the current connection."""

from saltext.mssql.utils._platform import is_windows

__virtualname__ = "win_mssql_database_user"


def __virtual__():
    if not is_windows():
        return False, "SQL Server principal inventory requires a Windows Minion"
    return __virtualname__


def list(database, instance_name="MSSQLSERVER", include_roles=False):
    """Return ``result`` and, on success, visible ``users``.

    Set ``include_roles=True`` to include visible direct roles only.
    An empty list does not prove that no database users exist.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_database_user.list database=Sales instance_name=ERP include_roles=True
    """
    return __salt__["win_mssql_security.database_users"](
        database=database, instance_name=instance_name, include_roles=include_roles
    )


def info(name, database, instance_name="MSSQLSERVER", include_roles=False):
    """Return ``result`` and, on success, ``exists`` and ``user``.

    Set ``include_roles=True`` to include visible direct roles only.
    A hidden database user may appear absent.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_database_user.info name=AppUser database=Sales instance_name=ERP include_roles=True
    """
    reply = __salt__["win_mssql_security.database_user_info"](
        name, database=database, instance_name=instance_name, include_roles=include_roles
    )
    # The legacy provider looks up any principal, including a same-name role.
    if reply.get("result") is True and (reply.get("user") or {}).get("user_type") == "DATABASE_ROLE":
        return {"result": True, "exists": False, "user": None}
    return reply
