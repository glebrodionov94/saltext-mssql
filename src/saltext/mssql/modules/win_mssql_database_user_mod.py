"""Inspect SQL Server database users visible to the current connection."""

from saltext.mssql.utils import _security
from saltext.mssql.utils._connection import connect as _connect
from saltext.mssql.utils._sql import execute_query as _execute_query
from saltext.mssql.utils._platform import is_windows

__virtualname__ = "win_mssql_database_user"


def __virtual__():
    if not is_windows():
        return False, "SQL Server principal inventory requires a Windows Minion"
    return __virtualname__


def list(database, instance_name="MSSQLSERVER", include_roles=False, include_settings=False):
    """Return ``result`` and, on success, visible ``items``.

    Set ``include_roles=True`` to include visible direct roles only.
    ``include_settings=True`` adds present options or None for incomplete metadata.
    An empty list does not prove that no database users exist.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_database_user.list database=Sales instance_name=ERP include_roles=True
    """
    return __salt__["win_mssql_security.database_users"](
        database=database, instance_name=instance_name, include_roles=include_roles,
        include_settings=include_settings,
    )


def info(name, database, instance_name="MSSQLSERVER", include_roles=False, include_settings=False):
    """Return ``result`` and, on success, ``exists`` and ``item``.

    Set ``include_roles=True`` to include visible direct roles only.
    ``include_settings=True`` adds present options or None for incomplete metadata.
    Missing visibility and type conflicts return result=False.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_database_user.info name=AppUser database=Sales instance_name=ERP include_roles=True
    """
    reply = __salt__["win_mssql_security.database_user_info"](
        name, database=database, instance_name=instance_name, include_roles=include_roles,
        include_settings=include_settings,
    )
    if reply.get("result") is True and (reply.get("item") or {}).get("state", {}).get("user_type") == "DATABASE_ROLE":
        return {"result": False, "error": "Principal type mismatch"}
    return reply


def orphaned(database, instance_name="MSSQLSERVER"):
    """Return ``database`` and ``items`` (name only) for missing SQL login SIDs.

    Requires VIEW ANY DEFINITION and database VIEW DEFINITION without
    individual metadata denials. Failure returns ``result=False`` and ``error``.
    This read-only check excludes contained users and Windows principals.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_database_user.orphaned database=Sales instance_name=ERP
    """
    try:
        _security.ident(database)
        conn = _connect(instance_name, __pillar__, 5, database)
        try:
            def query(sql, params=(), scope=None):
                return _execute_query(conn, sql, params)["rows"]

            _security.inspect_scope(query, None, {})
            _security.inspect_scope(query, database, {})
            result = _execute_query(conn, """
                SELECT dp.name
                FROM sys.database_principals AS dp
                LEFT JOIN sys.server_principals AS sp ON sp.sid = dp.sid AND sp.type = 'S'
                WHERE dp.type = 'S' AND dp.authentication_type = 1
                  AND dp.principal_id > 4 AND dp.sid IS NOT NULL AND sp.sid IS NULL
                ORDER BY dp.name
            """, ())
            if result["columns"] != ["name"]:
                raise _security.Refusal("Invalid principal catalog projection")
            items = [{"id": {"name": row["name"]},
                      "scope": {"instance_name": instance_name, "database": database},
                      "settings": None, "state": {"orphaned": True}} for row in result["rows"]]
            return {"result": True, "database": database, "items": items}
        finally:
            conn.close()
    except _security.Refusal:
        return {"result": False, "error": "Cannot verify database, catalog or metadata visibility"}
    except Exception:
        return {"result": False, "error": "Unable to read principal catalog"}
