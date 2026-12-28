"""Manage bounded options on an existing disabled FILE audit."""

from saltext.mssql.utils._ha_state import run as _apply

__virtualname__ = "win_mssql_audit_options"
_FUNCTION = "win_mssql_audit_options.manage"


def __virtual__():
    if _FUNCTION not in __salt__:
        return False, f"{_FUNCTION} unavailable"
    return __virtualname__


def managed(name, guid, instance_name="MSSQLSERVER", settings={},
            remove_filter=False, allow_change=False):
    """
    Keep a disabled FILE audit pinned by GUID. Preview without writes in test
    mode and return empty changes on repeat. A delta requires allow_change.
    Only numeric user-defined event filters are accepted. Never starts an audit.

    .. code-block:: yaml

        Trail:
          win_mssql_audit_options.managed:
            - guid: dae45032-9914-43aa-839f-f4a6d051baff
            - settings: {queue_delay: 2000}
            - allow_change: true
    """
    return _apply(name, __salt__[_FUNCTION], __opts__, name=name, guid=guid,
                  instance_name=instance_name, settings=settings, remove_filter=remove_filter,
                  allow_change=allow_change)
