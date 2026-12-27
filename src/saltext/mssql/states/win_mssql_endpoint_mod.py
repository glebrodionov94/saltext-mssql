"""Manage a database mirroring or Service Broker TCP endpoint."""

from saltext.mssql.utils._ha_state import apply as _apply

__virtualname__ = "win_mssql_endpoint"


def __virtual__():
    if "win_mssql_ha.manage" not in __salt__:
        return False, "win_mssql_ha is unavailable"
    return __virtualname__


def _manage(name, instance_name, ensure, endpoint_type, **kwargs):
    # The shared adapter omits None fields, which would select DatabaseMirroring.
    if endpoint_type not in ("DatabaseMirroring", "ServiceBroker"):
        return {
            "name": name, "result": False, "changes": {},
            "comment": "endpoint_type must be DatabaseMirroring or ServiceBroker",
        }
    return _apply(
        name, __salt__, __opts__, "endpoint", instance_name, ensure,
        endpoint_type=endpoint_type, **kwargs,
    )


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
    """
    Manage a local endpoint. Preview reports changes without writing; a match is a no-op.
    Stopping, disabling and rebinding require allow_disruption and no detected dependencies.

    .. code-block:: yaml

        HADR:
          win_mssql_endpoint.present:
            - endpoint_state: STARTED
            - port: 5022
    """
    return _manage(
        name, instance_name, "present", endpoint_type,
        port=port,
        ip_address=ip_address,
        state=endpoint_state,
        forwarding=forwarding,
        forwarding_size=forwarding_size,
        allow_disruption=allow_disruption,
    )


def absent(name, instance_name="MSSQLSERVER", endpoint_type="DatabaseMirroring", allow_drop=False):
    """
    Remove an inactive endpoint with no detected dependencies and allow_drop=True.
    Preview does not write; an absent endpoint needs no change.

    .. code-block:: yaml

        HADR:
          win_mssql_endpoint.absent:
            - endpoint_type: DatabaseMirroring
            - allow_drop: true
    """
    return _manage(
        name, instance_name, "absent", endpoint_type,
        allow_drop=allow_drop,
    )
