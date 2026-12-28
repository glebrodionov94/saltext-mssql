"""Manage explicit existing tempdb files."""

from saltext.mssql.utils import _operation

__virtualname__ = "win_mssql_tempdb"


def __virtual__():
    if "win_mssql_tempdb.manage" not in __salt__:
        return False, "The win_mssql_tempdb execution module is not available"
    return __virtualname__


def managed(name, settings, instance_name="MSSQLSERVER"):
    """Set startup size (increase only) and/or fixed growth in whole MB.

    Use exact existing logical names on standalone SQL Server 2019. Test mode
    previews without writes. Matching settings succeed with empty changes.
    Serialize administration; a failure can leave partial changes.

    .. code-block:: yaml

        tempdb_file_settings:
          win_mssql_tempdb.managed:
            - instance_name: MSSQLSERVER
            - settings:
                files:
                    tempdev:
                      size_mb: 1024
                      growth_mb: 64
    """
    try:
        preview = __opts__.get("test", False)
        if type(preview) is not bool:
            raise ValueError
        outcome = __salt__["win_mssql_tempdb.manage"](
            settings=settings, instance_name=instance_name, confirm=not preview, test=preview
        )
        report = _operation.state(name, outcome, preview)
        changes = report["changes"]
        if report["result"] is not False and ("error" in outcome or outcome.get("uncertain") or outcome.get("observed")):
            raise ValueError
        if changes:
            if set(changes) != {"files"} or not changes["files"]:
                raise ValueError
            for file, fields in changes["files"].items():
                for field, diff in fields.items():
                    if (field in outcome.get("observed", {}).get(file, {})
                            or set(diff) != {"old", "new"}
                            or diff["new"] != settings["files"][file][field]):
                        raise ValueError
        if report["result"] is False:
            report["comment"] = "Tempdb operation failed; inspect files before retrying"
        return report
    except Exception:
        return {"name": name, "result": False, "changes": {},
                "comment": "Cannot manage tempdb; inspect files before retrying"}
