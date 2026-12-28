"""Manage 32-bit and 64-bit SQL client aliases on Windows."""

from saltext.mssql.utils._instance_operation import apply as _apply

__virtualname__ = "win_mssql_alias"
_FUNCTION = "win_mssql_instance.manage_alias"


def __virtual__():
    if _FUNCTION not in __salt__:
        return False, f"{_FUNCTION} is unavailable"
    return __virtualname__


def present(name, settings):
    """Preview or reconcile both alias views; matching targets are unchanged.

    .. code-block:: yaml

        ERP:
          win_mssql_alias.present:
            - settings: {server_name: SQL01, tcp_port: 1433}
    """
    return _apply(name, __salt__[_FUNCTION], __opts__, name=name, settings=settings)


def absent(name, allow_drop=False):
    """Remove only the specified alias from the applicable registry views."""
    return _apply(name, __salt__[_FUNCTION], __opts__, name=name, ensure="absent", allow_drop=allow_drop)