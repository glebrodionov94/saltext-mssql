"""Manage a WSFC listener. Additional static addresses are retained."""

from saltext.mssql.utils._ha_state import apply as _apply

__virtualname__ = "win_mssql_ag_listener"


def __virtual__():
    if "win_mssql_ha.manage" not in __salt__:
        return False, "win_mssql_ha is unavailable"
    return __virtualname__


def present(name, group, instance_name="MSSQLSERVER", port=None, addresses=None, dhcp=None):
    """Manage a WSFC listener. Additional static addresses are retained."""
    return _apply(
        name,
        __salt__,
        __opts__,
        "listener",
        instance_name,
        "present",
        group=group,
        port=port,
        addresses=addresses,
        dhcp=dhcp,
    )


def absent(name, group, instance_name="MSSQLSERVER", allow_drop=False):
    """Remove only with allow_drop=True."""
    return _apply(
        name,
        __salt__,
        __opts__,
        "listener",
        instance_name,
        "absent",
        group=group,
        allow_drop=allow_drop,
    )
