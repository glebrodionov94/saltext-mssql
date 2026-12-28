"""Ordered, readback-verified local SQL Server storage changes."""

from saltext.mssql.utils._storage import valid_changes as _valid_changes

from saltext.mssql.utils import _operation

__virtualname__ = "win_mssql_storage"


def __virtual__():
    if "win_mssql_storage.manage" not in __salt__:
        return False, "win_mssql_storage execution module unavailable"
    return __virtualname__


def managed(name, settings, allow_remove=False,
            instance_name="MSSQLSERVER"):
    """Preview without writes; matching storage is a no-op. Removal needs explicit consent.

    .. code-block:: yaml

        Lab:
          win_mssql_storage.managed:
            - settings:
                files:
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
            name, settings=settings,
            allow_remove=allow_remove, instance_name=instance_name, test=test, confirm=not test,
        )
        report = _operation.state(name, result, test)
        if report["result"] is not False and "error" in result:
            return failed
        if not _valid_changes(report["changes"], settings, allow_remove):
            return failed
        return report
    except Exception:
        return failed
