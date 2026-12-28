"""Configure the local Always On service setting without restarting SQL Server."""

__virtualname__ = "win_mssql_always_on"


def __virtual__():
    if "win_mssql.always_on" not in __salt__:
        return False, "win_mssql.always_on is unavailable"
    return __virtualname__


def managed(name, enabled=True, allow_disable=False):
    """Use the SQL instance name as name. Report any pending restart separately."""
    ret = {"name": name, "result": False, "changes": {}, "comment": ""}
    try:
        if type(enabled) is not bool:
            raise ValueError("enabled must be a boolean")
        preview = __opts__.get("test", False)
        if type(preview) is not bool:
            raise ValueError
        status = __salt__["win_mssql.always_on"](
            instance_name=name,
            enabled=enabled,
            allow_disable=allow_disable,
            test=preview,
            confirm=not preview,
        )
        ret["result"] = status["result"]
        ret["changes"] = status["changes"]
        ret["comment"] = status.get("error") or status["comment"]
        if "restart_required" in status:
            ret["restart_required"] = status["restart_required"]
        if "restart_required_after" in status:
            ret["restart_required_after"] = status["restart_required_after"]
    except Exception:
        ret.update(result=False, comment="Local SQL Server operation failed; check the target before retrying")
    return ret
