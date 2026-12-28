"""Manage a database mirroring or Service Broker TCP endpoint."""

from saltext.mssql.utils._ha_state import apply as _apply

__virtualname__ = "win_mssql_endpoint"


def __virtual__():
    if "win_mssql_ha.manage" not in __salt__:
        return False, "win_mssql_ha is unavailable"
    return __virtualname__


def present(name, instance_name="MSSQLSERVER", settings={}, allow_disruption=False):
    """
    Manage a local endpoint. Preview reports changes without writing; a match is a no-op.
    Stopping, disabling and rebinding require allow_disruption and no detected dependencies.

    .. code-block:: yaml

        HADR:
          win_mssql_endpoint.present:
            - settings:
                state: STARTED
                port: 5022
    """
    if isinstance(settings, dict) and settings.get("endpoint_type", "DatabaseMirroring") is None:
        return dict(name=name, result=False, changes={}, comment="Invalid endpoint_type")
    return _apply(name, __salt__, __opts__, "endpoint", instance_name, "present",
                  settings=settings, allow_disruption=allow_disruption)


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
    if endpoint_type not in ("DatabaseMirroring", "ServiceBroker"):
        return dict(name=name, result=False, changes={}, comment="Invalid endpoint_type")
    return _apply(name, __salt__, __opts__, "endpoint", instance_name, "absent",
                  settings={"endpoint_type": endpoint_type}, allow_drop=allow_drop)
