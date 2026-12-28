"""Local SQL Server database-level options."""

from saltext.mssql.utils import _operation

__virtualname__ = "win_mssql_database_options"


def __virtual__():
    if "win_mssql_database_options.manage" not in __salt__:
        return False, "Database options execution module unavailable"
    return __virtualname__


def managed(name, settings, instance_name="MSSQLSERVER", confirm=False):
    """Preview without writes, apply with explicit consent and verify each change.

    Matching options are a no-op. Use confirm=True even on repeated applies.
    Plans with changes require an idle database and server activity visibility.
    A failed apply reports only verified changes; a failed preview reports none.

    .. code-block:: yaml

        Lab:
          win_mssql_database_options.managed:
            - instance_name: MSSQLSERVER
            - settings:
                auto_shrink: false
                auto_close: false
            - confirm: true
    """
    test = __opts__.get("test", False)
    failed = {
        "name": name,
        "result": False,
        "changes": {},
        "comment": "Database options call failed; verify current values before retrying",
    }
    if type(test) is not bool or type(confirm) is not bool or (not test and not confirm):
        failed["comment"] = "Use boolean test and confirm flags; apply requires confirm=True"
        return failed
    try:
        result = __salt__["win_mssql_database_options.manage"](
            name, settings=settings, instance_name=instance_name, test=test, confirm=not test
        )
        report = _operation.state(name, result, test)
        if report["result"] is not False and "error" in result:
            return failed
        changes = report["changes"]
        for key, diff in changes.items():
            if (
                key not in settings
                or not isinstance(diff, dict)
                or set(diff) != {"old", "new"}
                or diff["new"] != settings[key]
                or diff["old"] == diff["new"]
            ):
                return failed
        if report["result"] is False:
            if not test:
                failed["changes"] = changes
            return failed
    except Exception:
        return failed
    return report
