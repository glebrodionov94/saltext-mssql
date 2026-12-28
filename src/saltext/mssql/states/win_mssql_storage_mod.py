"""Ordered, readback-verified local SQL Server storage changes."""

from saltext.mssql.utils._storage import valid_change as _valid_change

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
    failed = {"name": name, "result": False, "changes": {},
              "comment": "Storage call failed; inspect storage before retrying"}
    if type(test) is not bool:
        return failed
    try:
        result = __salt__["win_mssql_storage.manage"](
            name, files=files, filegroups=filegroups, default_filegroup=default_filegroup,
            allow_remove=allow_remove, instance_name=instance_name, test=test, confirm=not test,
        )
        changes = result["changes"]
        ok = result["result"]
        if type(ok) is not bool or not isinstance(changes, dict) or (ok and "error" in result):
            return failed
        if not all(_valid_change(key, diff, files, filegroups, default_filegroup)
                   for key, diff in changes.items()):
            return failed
        if not ok:
            if not test:
                failed["changes"] = changes
            # Only fixed diagnostics and identifiers from this request cross the boundary.
            error = result.get("error")
            if isinstance(error, str):
                for token in ("Readback", "identity", "occupied", "path", "max_size",
                              "Default group", "VIEW DEFINITION"):
                    if token.lower() in error.lower():
                        failed["comment"] = f"Storage check failed: {token}; inspect storage"
                        if token == "occupied":
                            failed["comment"] = "Storage path occupied or unavailable"
                        if token == "Readback" and "identity" in error:
                            failed["comment"] = "Readback identity mismatch; inspect storage"
                        break
                for item in files or {}:
                    if error.startswith(f"Storage step add_file:{item} failed;"):
                        failed["comment"] = f"Storage addition failed for {item}; inspect storage"
            return failed
    except Exception:
        return failed
    message = "Storage already matches"
    if changes:
        message = "Storage would change" if test else "Storage changes verified"
    return {"name": name, "result": None if test and changes else True,
            "changes": changes, "comment": message}
