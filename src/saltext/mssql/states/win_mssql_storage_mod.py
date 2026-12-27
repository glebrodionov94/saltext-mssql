"""Ordered, readback-verified local SQL Server storage changes."""

__virtualname__ = "win_mssql_storage"


def __virtual__():
    if "win_mssql_storage.manage" not in __salt__:
        return False, "win_mssql_storage execution module unavailable"
    return __virtualname__


def managed(name, files=None, filegroups=None, default_filegroup=None, allow_remove=False,
            instance_name="MSSQLSERVER"):
    """Preview without writes; matching storage is a no-op. Removal needs explicit consent.

    .. code-block:: yaml

        Lab:
          win_mssql_storage.managed:
            - files:
                data:
                  growth: 64MB
    """
    test = __opts__.get("test", False)
    result = __salt__["win_mssql_storage.manage"](
        name, files=files, filegroups=filegroups, default_filegroup=default_filegroup,
        allow_remove=allow_remove, instance_name=instance_name, test=test, confirm=test is False,
    )
    changes = result["changes"]
    ok = result["result"]
    message = "Storage already matches"
    if changes:
        message = "Storage would change" if test else "Storage changes verified"
    return {"name": name, "result": None if ok and test and changes else ok,
            "changes": changes, "comment": result.get("error", message)}
