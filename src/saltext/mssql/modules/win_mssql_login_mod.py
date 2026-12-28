"""Inspect SQL Server logins visible to the current connection."""

from saltext.mssql.utils._platform import is_windows

__virtualname__ = "win_mssql_login"


def __virtual__():
    if not is_windows():
        return False, "SQL Server principal inventory requires a Windows Minion"
    return __virtualname__


def list(instance_name="MSSQLSERVER", include_roles=False, include_settings=False):
    """Return ``result`` and, on success, visible ``items``.

    Set ``include_roles=True`` to include visible direct roles only.
    ``include_settings=True`` adds present options or None for incomplete metadata.
    An empty list does not prove that no logins exist.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_login.list instance_name=ERP include_roles=True
    """
    return __salt__["win_mssql_security.login_list"](
        instance_name=instance_name, include_roles=include_roles,
        include_settings=include_settings,
    )


def info(name, instance_name="MSSQLSERVER", include_roles=False, include_settings=False):
    """Return ``result`` and, on success, ``exists`` and ``item``.

    Set ``include_roles=True`` to include visible direct roles only.
    ``include_settings=True`` adds present options or None for incomplete metadata.
    Missing visibility and type conflicts return result=False.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_login.info name=AppLogin instance_name=ERP include_roles=True
    """
    reply = __salt__["win_mssql_security.login_info"](
        name, instance_name=instance_name, include_roles=include_roles,
        include_settings=include_settings,
    )
    if reply.get("result") is True and (reply.get("item") or {}).get("state", {}).get("login_type") == "SERVER_ROLE":
        return {"result": False, "error": "Principal type mismatch"}
    return reply
