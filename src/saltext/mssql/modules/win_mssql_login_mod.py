"""Inspect SQL Server logins visible to the current connection."""

from saltext.mssql.utils._platform import is_windows

__virtualname__ = "win_mssql_login"


def __virtual__():
    if not is_windows():
        return False, "SQL Server principal inventory requires a Windows Minion"
    return __virtualname__


def list(instance_name="MSSQLSERVER", include_roles=False):
    """Return ``result`` and, on success, visible ``logins``.

    Set ``include_roles=True`` to include visible direct roles only.
    An empty list does not prove that no logins exist.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_login.list instance_name=ERP include_roles=True
    """
    return __salt__["win_mssql_security.login_list"](
        instance_name=instance_name, include_roles=include_roles
    )


def info(name, instance_name="MSSQLSERVER", include_roles=False):
    """Return ``result`` and, on success, ``exists`` and ``login``.

    Set ``include_roles=True`` to include visible direct roles only.
    A hidden login may appear absent.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_login.info name=AppLogin instance_name=ERP include_roles=True
    """
    reply = __salt__["win_mssql_security.login_info"](
        name, instance_name=instance_name, include_roles=include_roles
    )
    # The legacy provider looks up any principal, including a same-name role.
    if reply.get("result") is True and (reply.get("login") or {}).get("login_type") == "SERVER_ROLE":
        return {"result": True, "exists": False, "login": None}
    return reply
