"""Manage native snapshots and snapshot isolation independently."""

from saltext.mssql.utils import _operation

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
    failed = {"name": name, "result": False, "changes": {},
              "comment": "Snapshot operation failed; verify catalog and readback before retrying"}
    if type(test) is not bool:
        return failed
    try:
        report = __salt__[f"win_mssql_snapshot.{action}"](
            name=name, instance_name=instance_name, test=test, confirm=not test, **kwargs
        )
        result = _operation.state(name, report, test)
        if result["result"] is False or "error" in report:
            return failed
        changes = result["changes"]
        if changes and action == "isolation":
            enabled = kwargs["enabled"]
            if (set(changes) != {"enabled"}
                    or set(changes["enabled"]) != {"old", "new"}
                    or changes["enabled"]["new"] is not enabled
                    or changes["enabled"]["old"] is not (not enabled)):
                return failed
        elif changes:
            paths = {k: v.replace("/", "\\") for k, v in kwargs["files"].items()}
            created = {"name": name, "source": kwargs["source"], "files": paths}
            if changes != {"snapshot": {"old": None, "new": created}}:
                return failed
    except Exception:
        return failed
    return result
