"""Manage explicit existing tempdb files."""

__virtualname__ = "win_mssql_tempdb"


def __virtual__():
    if "win_mssql_tempdb.manage" not in __salt__:
        return False, "The win_mssql_tempdb execution module is not available"
    return __virtualname__


def managed(name, files, instance_name="MSSQLSERVER"):
    """Set startup size (increase only) and/or fixed growth in whole MB.

    Use exact existing logical names on standalone SQL Server 2019. Test mode
    previews without writes. Matching settings succeed with empty changes.
    Serialize administration; a failure can leave partial changes.

    .. code-block:: yaml

        tempdb_file_settings:
          win_mssql_tempdb.managed:
            - instance_name: MSSQLSERVER
            - files:
                tempdev:
                  size_mb: 1024
                  growth_mb: 64
    """
    try:
        preview = __opts__.get("test", False)
        if type(preview) is not bool:
            raise ValueError
        outcome = __salt__["win_mssql_tempdb.manage"](
            files=files, instance_name=instance_name, confirm=not preview, test=preview
        )
        return {"name": name, "result": outcome["result"], "changes": outcome["changes"],
                "comment": outcome["comment"]}
    except Exception:
        return {"name": name, "result": False, "changes": {},
                "comment": "Cannot manage tempdb; inspect files before retrying"}
