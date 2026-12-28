"""Idempotent state for SQL Server min/max server memory."""
from __future__ import annotations

from saltext.mssql.utils._instance_operation import apply as _apply

__virtualname__ = "win_mssql_memory"
_FUNCTION = "win_mssql_memory.manage"


def __virtual__():
    if _FUNCTION not in __salt__:
        return False, f"{_FUNCTION} is unavailable"
    return __virtualname__


def managed(name, settings, instance_name="MSSQLSERVER"):
    """Manage standalone memory limits under exclusive configuration access.

    Choose MB or integer percent of physical memory per bound (minimum
    0-99, maximum 1-99). ``dynamic_alloc=True`` requests an automatic
    maximum instead of MB or percent. Calculated settings require a successful
    warning-free ``win_mssql_sizing.plan``; MAXDOP is never applied.

    ``name`` labels the state; only ``instance_name`` selects the instance.
    Omitted limits are preserved. Test mode previews changes without writes;
    matching limits return no changes. Writes are separate, not atomic.

    .. code-block:: yaml

        memory_budget:
          win_mssql_memory.managed:
            - instance_name: MSSQLSERVER
            - settings: {min_memory_mb: 1024, max_memory_mb: 12288}
    """
    return _apply(name, __salt__[_FUNCTION], __opts__, settings=settings, instance_name=instance_name)


def absent(name, instance_name="MSSQLSERVER"):
    """Restore configured defaults (0 and 2147483647 MB) under exclusive access.

    SQL Server's configured zero with an effective unlimited maximum also
    matches. Matching defaults are unchanged; test mode previews without writes.

    .. code-block:: yaml

        reset_memory:
          win_mssql_memory.absent:
            - instance_name: MSSQLSERVER
    """
    return managed(name, {"min_memory_mb": 0, "max_memory_mb": 2147483647}, instance_name)
