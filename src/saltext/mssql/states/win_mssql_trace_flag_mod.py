"""Manage SQL Server startup trace flags without restarting the service."""

from saltext.mssql.utils._instance_state import apply as _apply

__virtualname__ = "win_mssql_trace_flag"
_FUNCTION = "win_mssql_instance.manage_trace_flags"


def __virtual__():
    if _FUNCTION not in __salt__:
        return False, f"{_FUNCTION} is unavailable"
    return __virtualname__


def managed(name, flags=None, include=None, exclude=None, clear_all=False, allow_remove=False):
    """Use the local instance name. Choose flags, include/exclude or clear_all.
    Use unique integers 1..2147483647. Removal requires allow_remove=True.
    Preview and already matching sets do not write.

    .. code-block:: yaml

        trace_backup:
          win_mssql_trace_flag.managed:
            - name: MSSQLSERVER
            - include: [3226]
    """
    return _apply(
        name, __salt__[_FUNCTION], __opts__, instance_name=name, flags=flags, include=include,
        exclude=exclude, clear_all=clear_all, allow_remove=allow_remove,
    )
