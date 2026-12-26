"""Manage 32-bit and 64-bit SQL client aliases on Windows."""

from saltext.mssql.utils._instance_state import apply as _apply

__virtualname__ = "win_mssql_alias"
_FUNCTION = "win_mssql_instance.manage_alias"


def __virtual__():
    if _FUNCTION not in __salt__:
        return False, f"{_FUNCTION} is unavailable"
    return __virtualname__


def present(name, server_name, protocol="TCP", tcp_port=None, use_dynamic_tcp_port=False):
    """Ensure the alias points to a fixed TCP port, a dynamic instance or a named pipe."""
    return _apply(
        name, __salt__[_FUNCTION], __opts__, name=name, server_name=server_name,
        protocol=protocol, tcp_port=tcp_port, use_dynamic_tcp_port=use_dynamic_tcp_port,
    )


def absent(name, allow_drop=False):
    """Remove only the specified alias from the applicable registry views."""
    return _apply(name, __salt__[_FUNCTION], __opts__, name=name, ensure="absent", allow_drop=allow_drop)
