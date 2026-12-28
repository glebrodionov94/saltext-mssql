"""Manage local inbound SQL service rules in Windows Firewall."""

from saltext.mssql.utils._instance_operation import apply as _apply

__virtualname__ = "win_mssql_firewall"
_FUNCTION = "win_mssql_host.manage_firewall"


def __virtual__():
    if _FUNCTION not in __salt__:
        return False, f"{_FUNCTION} is unavailable"
    return __virtualname__


def present(
    name, remote_addresses, instance_name="MSSQLSERVER", feature="SQLENGINE", port=None,
    profiles=None, allow_any=False,
):
    """Maintain one rule for SQLENGINE, AS or BROWSER. The default profile is Domain."""
    return _apply(
        name, __salt__[_FUNCTION], __opts__, name=name, remote_addresses=remote_addresses,
        instance_name=instance_name, feature=feature, port=port, profiles=profiles, allow_any=allow_any,
    )


def absent(name, allow_drop=False):
    """Remove only a rule bearing the extension's ownership marker."""
    return _apply(
        name, __salt__[_FUNCTION], __opts__, name=name, ensure="absent", allow_drop=allow_drop,
    )
