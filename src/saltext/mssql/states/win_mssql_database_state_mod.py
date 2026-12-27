"""Manage database availability without terminating sessions."""

__virtualname__ = "win_mssql_database_state"
_FUNCTION = "win_mssql_database_state.manage"


def __virtual__():
    if _FUNCTION not in __salt__:
        return False, f"{_FUNCTION} is unavailable"
    return __virtualname__


def _apply(name, desired, instance_name, allow_offline):
    ret = {"name": name, "result": False, "changes": {}, "comment": ""}
    test = __opts__.get("test", False)
    if type(test) is not bool:
        ret["comment"] = "test must be a boolean"
    elif desired == "OFFLINE" and allow_offline is not True:
        ret["comment"] = "OFFLINE requires allow_offline=True"
    else:
        try:
            response = __salt__[_FUNCTION](
                name=name, desired=desired, instance_name=instance_name,
                allow_offline=allow_offline, confirm=not test, test=test,
            )
            status = response["result"]
            changes = response["changes"]
            if type(status) is not bool and not (test and status is None):
                raise ValueError("Invalid database state result")
            if not isinstance(changes, dict):
                raise ValueError("Invalid database state changes")
            if status is False:
                ret["changes"] = {} if test else changes
                ret["comment"] = response.get("error") or response["comment"]
            else:
                ret.update(
                    result=None if test and changes else status,
                    changes=changes,
                    comment=response["comment"],
                )
        except Exception:
            ret["comment"] = "Database state call failed; verify state before retrying"
    return ret


def online(name, instance_name="MSSQLSERVER"):
    """
    Bring an eligible local database ONLINE and verify access. Already ONLINE
    is a no-op; test mode previews a transition without writing.

    .. code-block:: yaml

        Sales:
          win_mssql_database_state.online:
            - instance_name: MSSQLSERVER
    """
    return _apply(name, "ONLINE", instance_name, False)


def offline(name, instance_name="MSSQLSERVER", allow_offline=False):
    """
    Take an idle local database OFFLINE only with literal allow_offline: true.
    Already OFFLINE is a no-op; test mode previews without disconnecting users
    or writing. An in-use database is refused, not drained.

    .. code-block:: yaml

        Sales:
          win_mssql_database_state.offline:
            - instance_name: MSSQLSERVER
            - allow_offline: true
    """
    return _apply(name, "OFFLINE", instance_name, allow_offline)
