"""Manage a database mirroring or Service Broker TCP endpoint."""

from saltext.mssql.utils._ha_state import apply as _apply

__virtualname__ = "win_mssql_endpoint"


def __virtual__():
    if "win_mssql_ha.manage" not in __salt__:
        return False, "win_mssql_ha is unavailable"
    return __virtualname__


def present(
    name,
    instance_name="MSSQLSERVER",
    endpoint_type="DatabaseMirroring",
    port=None,
    ip_address=None,
    endpoint_state=None,
    forwarding=None,
    forwarding_size=None,
    allow_disruption=False,
):
    """Manage a database mirroring or Service Broker TCP endpoint."""
    return _apply(
        name,
        __salt__,
        __opts__,
        "endpoint",
        instance_name,
        "present",
        endpoint_type=endpoint_type,
        port=port,
        ip_address=ip_address,
        state=endpoint_state,
        forwarding=forwarding,
        forwarding_size=forwarding_size,
        allow_disruption=allow_disruption,
    )


def absent(name, instance_name="MSSQLSERVER", endpoint_type="DatabaseMirroring", allow_drop=False):
    """Remove only with allow_drop=True."""
    return _apply(
        name,
        __salt__,
        __opts__,
        "endpoint",
        instance_name,
        "absent",
        endpoint_type=endpoint_type,
        allow_drop=allow_drop,
    )
