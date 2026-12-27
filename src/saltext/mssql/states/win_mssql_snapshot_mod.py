"""Manage native snapshots and snapshot isolation independently."""

__virtualname__ = "win_mssql_snapshot"


def __virtual__():
    if not all(f"win_mssql_snapshot.{fn}" in __salt__ for fn in ("create", "isolation")):
        return False, "win_mssql_snapshot execution module unavailable"
    return __virtualname__


def present(name, source, files, instance_name="MSSQLSERVER"):
    """Preview without writes; a matching snapshot stays unchanged, never refreshed.

    .. code-block:: yaml

        LabPoint:
          win_mssql_snapshot.present:
            - source: Lab
            - files:
                Lab: D:/SQL/Lab.ss
            - instance_name: MSSQLSERVER
    """
    return _manage("create", name, instance_name, source=source, files=files)


def isolation(name, enabled, instance_name="MSSQLSERVER"):
    """Preview without writes; matching ALLOW_SNAPSHOT_ISOLATION is a no-op.

    .. code-block:: yaml

        Lab:
          win_mssql_snapshot.isolation:
            - enabled: true
            - instance_name: MSSQLSERVER
    """
    return _manage("isolation", name, instance_name, enabled=enabled)


def _manage(action, name, instance_name, **kwargs):
    test = __opts__.get("test", False)
    report = __salt__[f"win_mssql_snapshot.{action}"](
        name=name, instance_name=instance_name, test=test, confirm=test is False, **kwargs
    )
    changes = report.get("changes", {})
    ok = report.get("result") is True
    if not ok:
        comment = report.get("error", "Snapshot operation failed")
    elif not changes:
        comment = "Already in the requested state"
    else:
        comment = "Snapshot change planned" if test else "Snapshot change verified"
    return {"name": name, "result": None if ok and changes and test else ok,
            "changes": changes, "comment": comment}
