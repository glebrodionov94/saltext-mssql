"""Manage local SQL Server instance startup parameters."""

from saltext.mssql.utils._instance_state import apply as _apply

__virtualname__ = "win_mssql_instance"
_FUNCTION = "win_mssql_instance.manage_startup_parameters"


def __virtual__():
    if _FUNCTION not in __salt__:
        return False, f"{_FUNCTION} is unavailable"
    return __virtualname__


def startup_parameters(
    name, instance_name="MSSQLSERVER", trace_flags=None, internal_trace_flags=None,
    allow_remove=False,
):
    """
    Reconcile exact -T and/or -t lists for instance_name, not the state ID.
    Omit unmanaged families. Removal requires allow_remove=True. Test mode
    previews differences; matching lists do not write. Never restart SQL.

    .. code-block:: yaml

        erp-startup:
          win_mssql_instance.startup_parameters:
            - instance_name: ERP
            - trace_flags: [3226]
    """
    return _apply(
        name, __salt__[_FUNCTION], __opts__, instance_name=instance_name,
        trace_flags=trace_flags, internal_trace_flags=internal_trace_flags,
        allow_remove=allow_remove,
    )
