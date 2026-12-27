"""Manage a bounded SQL Server marker on the local Minion."""

__virtualname__ = "win_mssql_script"


def __virtual__():
    if "win_mssql_script.apply" not in __salt__:
        return False, "win_mssql_script execution module unavailable"
    return __virtualname__


_ERRORS = {
    "InvalidInput": "Invalid SQL source, syntax, parameters or target",
    "UnsupportedEngine": "Cannot verify a supported local SQL Server engine",
    "ReadError": "Cannot verify the restricted marker count",
    "WriteError": "Write failed. Verify the outcome before retrying",
    "VerificationError": "Write completed but marker could not be verified",
}


def applied(name, database, test_sql, set_sql, test_parameters=None, set_parameters=None,
            instance_name="MSSQLSERVER", timeout=5, statement_timeout=30, confirm=False):
    """Preview without writes; a matching marker is a no-op.

    Supply a restricted count and matching INSERT or one-row UPDATE. Application
    requires literal confirm=True. Recheck the marker after one write, never retry.

    .. code-block:: yaml

        reports-marker:
          win_mssql_script.applied:
            - database: Reports
            - test_sql: 'SELECT COUNT(*) AS value FROM dbo.Markers WHERE id = ?'
            - test_parameters: [7]
            - set_sql: 'INSERT INTO dbo.Markers (id) VALUES (?)'
            - set_parameters: [7]
            - confirm: true
    """
    test = __opts__.get("test", False)
    ret = {"name": name, "result": False, "changes": {},
           "comment": "Require boolean test and confirm=True to apply"}
    if type(test) is not bool or type(confirm) is not bool or (not test and not confirm):
        return ret
    ret["comment"] = "Script operation failed. Verify the outcome before retrying"
    try:
        report = __salt__["win_mssql_script.apply"](
            database=database, instance_name=instance_name, test_sql=test_sql, set_sql=set_sql,
            test_parameters=test_parameters, set_parameters=set_parameters, timeout=timeout,
            statement_timeout=statement_timeout, test=test, confirm=confirm,
        )
        if report["result"] is False:
            kind = report.get("error_type")
            if kind == "VerificationError":
                evidence = report.get("changes")
                if test or not isinstance(evidence, dict) or evidence.get("set_executed") is not True:
                    return ret
                ret["changes"] = {"set_executed": True}
            ret["comment"] = _ERRORS.get(kind, ret["comment"])
            return ret
        if report["result"] is not True or not isinstance(report["changes"], dict):
            return ret
        changes = {}
        if report["changes"]:
            delta = report["changes"]["compliant"]
            if (set(report["changes"]) != {"compliant"} or not isinstance(delta, dict)
                    or set(delta) != {"old", "new"}
                    or delta["old"] is not False or delta["new"] is not True):
                return ret
            changes = {"compliant": {"old": False, "new": True}}
    except Exception:
        return ret
    comment = "Marker already matches"
    if changes:
        comment = "Marker change planned" if test else "Marker change verified"
    return {"name": name, "result": None if test and changes else True, "changes": changes,
            "comment": comment}
