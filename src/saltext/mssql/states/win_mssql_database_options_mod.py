"""Local SQL Server database-level options."""

__virtualname__ = "win_mssql_database_options"


def __virtual__():
    if "win_mssql_database_options.manage" not in __salt__:
        return False, "Database options execution module unavailable"
    return __virtualname__


def managed(name, properties, instance_name="MSSQLSERVER", confirm=False):
    """Preview without writes, apply with explicit consent and verify each change.

    Matching options are a no-op. Use confirm=True even on repeated applies.

    .. code-block:: yaml

        Lab:
          win_mssql_database_options.managed:
            - instance_name: MSSQLSERVER
            - properties:
                maxdop: 2
            - confirm: true
    """
    test = __opts__.get("test", False)
    result = __salt__["win_mssql_database_options.manage"](
        name, properties=properties, instance_name=instance_name, test=test, confirm=confirm
    )
    changes = result["changes"]
    ok = result["result"]
    comment = "Database options already match"
    if changes:
        comment = "Database options would change" if test else "Database options verified"
    return {
        "name": name,
        "result": None if ok and test and changes else ok,
        "changes": changes,
        "comment": result.get("error", comment),
    }
