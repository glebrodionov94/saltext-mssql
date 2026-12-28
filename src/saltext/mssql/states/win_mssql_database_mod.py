"""Idempotent Salt states for local SQL Server databases."""
from __future__ import annotations

from saltext.mssql.utils._database import reconcile as _reconcile

from saltext.mssql.utils import _operation

__virtualname__ = "win_mssql_database"

def __virtual__():
    if "win_mssql.database_info" not in __salt__:
        return False, "The win_mssql execution module is not available"
    return __virtualname__


def _state(name, mode, instance_name, **options):
    test = __opts__.get("test", False)
    report = _reconcile(__salt__, name, mode=mode, instance_name=instance_name, test=test, **options)
    return _operation.state(name, report, test)


def present(name, instance_name="MSSQLSERVER", settings={}):
    """Preview requested properties, then apply and verify only differences.

    Return empty changes on convergence. A failed operation may leave a
    partially configured database; never drop it as automatic rollback.

    .. code-block:: yaml

        Lab:
          win_mssql_database.present:
            - settings:
                compatibility_level: 150
                recovery_model: SIMPLE
    """
    return _state(name, "present", instance_name, settings=settings)


def absent(name, instance_name="MSSQLSERVER", allow_drop=False):
    """Return empty changes if absent; preview or verify a single drop otherwise.

    System databases are protected. Removal requires explicit allow_drop=True.
    A failed readback leaves the outcome unverified; inspect before retrying.

    .. code-block:: yaml

        RetiredLab:
          win_mssql_database.absent:
            - allow_drop: false
    """
    return _state(name, "drop", instance_name, allow_drop=allow_drop)


def managed(name, instance_name="MSSQLSERVER", settings={}):
    """Enforce database presence and settings; preview drift or return an empty no-op.

    .. code-block:: yaml

        Lab:
          win_mssql_database.managed:
            - settings: {recovery_model: SIMPLE}
    """
    return _state(name, "present", instance_name, settings=settings)
