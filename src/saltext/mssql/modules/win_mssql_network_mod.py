"""Read local SQL Server network configuration without connecting to SQL Server."""

from saltext.mssql.utils import _network
from saltext.mssql.utils import _network_scope
from saltext.mssql.utils import _platform

__virtualname__ = "win_mssql_network"


def __virtual__():
    if not _platform.is_windows():
        return False, "win_mssql_network requires a local Windows Minion"
    return __virtualname__


def info(instance_name="MSSQLSERVER"):
    """Return result, local setup metadata and configured protocols or a sanitized error.

    IP groups are registry values, not proof of listeners or connectivity.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_network.info instance_name=MSSQLSERVER
    """
    try:
        return {"result": True, **_network.inventory(instance_name)}
    except _network.Refusal as exc:
        return {"result": False, "error": str(exc)}
    except Exception:
        return {"result": False, "error": "Cannot read local SQL Server network configuration"}


def plan(settings, instance_name="MSSQLSERVER"):
    """Return a read-only diff with result, changes and restart_required_if_applied.

    Pass a mapping with keep_alive_ms, pipe_name, listen_on_all_ips or bindings.
    Use IPAll in listen-all mode. Pin each active IPn by its current ip_address
    before requesting enabled, tcp_port or use_dynamic_port: true. No writes,
    service actions, firewall operations or network tests are available.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_network.plan 'settings={keep_alive_ms: 45000}'
    """
    result = {"result": False, "applied": False, "changes": {}}
    try:
        current = _network.inventory(instance_name, standalone=True)
        changes = _network.diff(current["protocols"], settings)
        result.update(result=True, instance_name=current["instance_name"], changes=changes,
                      restart_required_if_applied=bool(changes))
    except _network.Refusal as exc:
        result["error"] = str(exc)
    except Exception:
        result["error"] = "Cannot plan local SQL Server network configuration"
    return result


def firewall_scope(product, service_name=None):
    """Describe local SSRS, PBIRS or SSIS firewall requirements, not reachability.

    Optionally pin SSIS by its exact service name. Result indicates whether
    registration and scope were identified. Ready is always unknown (null).
    No firewall operations, service changes, SQL connections or probes.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_network.firewall_scope product=SSIS service_name=MsDtsServer150
    """
    result = {"result": False, "ready": None, "applied": False, "changes": {}}
    try:
        result.update(_network_scope.describe(product, service_name))
        result["result"] = True
    except _network_scope.Refusal as exc:
        result["error"] = str(exc)
    except Exception:
        result["error"] = "Cannot verify local product registration and network requirements"
    return result
