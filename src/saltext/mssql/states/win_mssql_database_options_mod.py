"""Local SQL Server database-level options."""

__virtualname__ = "win_mssql_database_options"


def __virtual__():
    if "win_mssql_database_options.manage" not in __salt__:
        return False, "Database options execution module unavailable"
    return __virtualname__


def managed(name, properties, instance_name="MSSQLSERVER", confirm=False):
    """Preview without writes, apply with explicit consent and verify each change.

    Matching options are a no-op. Use confirm=True even on repeated applies.
    Plans with changes require an idle database and server activity visibility.
    A failed apply reports only verified changes; a failed preview reports none.

    .. code-block:: yaml

        Lab:
          win_mssql_database_options.managed:
            - instance_name: MSSQLSERVER
            - properties:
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
            name, properties=properties, instance_name=instance_name, test=test, confirm=not test
        )
        changes = result["changes"]
        ok = result["result"]
        if type(ok) is not bool or not isinstance(changes, dict):
            return failed
        if ok and "error" in result:
            return failed
        for key, diff in changes.items():
            if (
                key not in properties
                or not isinstance(diff, dict)
                or set(diff) != {"old", "new"}
                or diff["new"] != properties[key]
                or diff["old"] == diff["new"]
            ):
                return failed
        if not ok:
            if not test:
                failed["changes"] = changes
            if isinstance(result.get("error"), str) and result["error"]:
                failed["comment"] = result["error"]
            return failed
    except Exception:
        return failed
    comment = "Database options already match"
    if changes:
        comment = "Database options would change" if test else "Database options verified"
    return {
        "name": name,
        "result": None if test and changes else True,
        "changes": changes,
        "comment": comment,
    }
