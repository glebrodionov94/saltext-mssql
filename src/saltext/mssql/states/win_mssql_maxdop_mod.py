"""Idempotent state for SQL Server MAXDOP."""
from __future__ import annotations

from saltext.mssql.utils._instance_operation import apply as _apply

__virtualname__ = "win_mssql_maxdop"
_FUNCTION = "win_mssql_maxdop.manage"


def __virtual__():
    if _FUNCTION not in __salt__:
        return False, f"{_FUNCTION} is unavailable"
    return __virtualname__


def managed(name, settings, instance_name="MSSQLSERVER"):
    """Manage MAXDOP under exclusive instance configuration access.

    Specify either an explicit ``value`` or ``dynamic_alloc: true``. Dynamic
    mode uses only the MAXDOP recommendation from ``win_mssql_sizing.plan``
    for a supported SQL Server 2019+ local standalone instance. It never sets memory options.
    ``name`` labels the state; ``instance_name`` selects the instance. Use 0
    to reset MAXDOP. Test mode previews without writes. Matching configured
    and active values return success with no changes.

    .. code-block:: yaml

        limit_parallelism:
          win_mssql_maxdop.managed:
            - settings: {value: 4}
            - instance_name: REPORTS
    """
    return _apply(name, __salt__[_FUNCTION], __opts__, settings=settings, instance_name=instance_name)


def absent(name, instance_name="MSSQLSERVER"):
    """Reset MAXDOP to zero. Preview never writes; an active zero is a no-op.

    .. code-block:: yaml

        reset_parallelism:
          win_mssql_maxdop.absent:
            - instance_name: REPORTS
    """
    return managed(name, {"value": 0}, instance_name)
