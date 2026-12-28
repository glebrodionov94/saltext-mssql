"""Idempotent Salt states for local SQL Server databases."""
from __future__ import annotations

from saltext.mssql.utils._database import reconcile as _reconcile

__virtualname__ = "win_mssql_database"

def __virtual__():
    if "win_mssql.database_info" not in __salt__:
        return False, "The win_mssql execution module is not available"
    return __virtualname__


def _state(*args, **kwargs):
    report = _reconcile(*args, **kwargs)
    return {key: report[key] for key in ("name", "result", "changes", "comment")}


def present(name, instance_name="MSSQLSERVER", recovery_model=None,
            compatibility_level=None, collation=None, owner=None):
    """Preview requested properties, then apply and verify only differences.

    Return empty changes on convergence. A failed operation may leave a
    partially configured database; never drop it as automatic rollback.

    .. code-block:: yaml

        Lab:
          win_mssql_database.present:
            - compatibility_level: 150
            - recovery_model: SIMPLE
    """
    return _state(
        __salt__, name, mode="present", instance_name=instance_name,
        recovery_model=recovery_model, compatibility_level=compatibility_level,
        collation=collation, owner=owner, test=__opts__.get("test", False),
    )


def absent(name, instance_name="MSSQLSERVER", allow_drop=False):
    """Return empty changes if absent; preview or verify a single drop otherwise.

    System databases are protected. Removal requires explicit allow_drop=True.
    A failed readback leaves the outcome unverified; inspect before retrying.

    .. code-block:: yaml

        RetiredLab:
          win_mssql_database.absent:
            - allow_drop: false
    """
    return _state(
        __salt__, name, mode="drop", instance_name=instance_name,
        allow_drop=allow_drop, test=__opts__.get("test", False),
    )


def managed(name, **kwargs):
    """Alias for present; use this when enforcing database properties."""
    return present(name, **kwargs)
