"""Inspect SQL TCP listeners and manage local SQL Server network configuration."""

from contextlib import closing as _closing

from saltext.mssql.utils import _connection
from saltext.mssql.utils import _network
from saltext.mssql.utils import _network_scope
from saltext.mssql.utils import _odbc
from saltext.mssql.utils import _platform
from saltext.mssql.utils import _sql

__virtualname__ = "win_mssql_network"


def __virtual__():
    if not _platform.is_windows():
        return False, "win_mssql_network requires a local Windows Minion"
    return __virtualname__


def info(instance_name="MSSQLSERVER", include_settings=False):
    """Return result, local setup metadata and configured protocols or a sanitized error.

    IP groups are registry values, not proof of listeners or connectivity.
    include_settings adds per-setter arguments and reasons for omissions.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_network.info instance_name=MSSQLSERVER
    """
    try:
        if type(include_settings) is not bool:
            raise _network.Refusal("include_settings must be boolean")
        current = _network.inventory(instance_name, standalone=include_settings)
        result = {"result": True, **current}
        if include_settings:
            result.update(_network.projection(current))
        return result
    except _network.Refusal as exc:
        return {"result": False, "error": str(exc)}
    except Exception:
        return {"result": False, "error": "Cannot read local SQL Server network configuration"}


def plan(settings, instance_name="MSSQLSERVER"):
    """Return a read-only diff with result, changes and restart_required_if_applied.

    Pass a mapping with keep_alive_ms, pipe_name, listen_on_all_ips or bindings.
    Use IPAll in listen-all mode. Pin each active IPn by its current ip_address
    before requesting enabled, tcp_port or use_dynamic_port: true. This plan never
    writes, controls services, changes firewall rules or probes the network.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_network.plan 'settings={keep_alive_ms: 45000}'
    """
    result = {"result": False, "applied": False, "changes": {}}
    try:
        current = _network.inventory(instance_name, standalone=True)
        changes = _network.diff(current["protocols"], settings)
        result.update(result=True, instance_name=current["instance_name"], changes=changes,
                      applicable=_network.applicable(current, settings),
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


def set_tcp_bindings(bindings, instance_id, instance_name="MSSQLSERVER", confirm=False, test=False):
    """Reconcile active IPn groups on a local standalone engine in per-IP mode.

    Pin instance_id and each current ip_address from info. Use enabled,
    tcp_port or use_dynamic_port: true. Preview returns changes, rollback
    values and service restart impact. Writes require confirm=True; there
    is no automatic restart or rollback. Check result before using applied.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_network.set_tcp_bindings instance_name=ERP instance_id=MSSQL15.ERP 'bindings={IP2: {ip_address: 192.0.2.1, tcp_port: 51433}}' test=True
    """
    result = {"result": False, "applied": False, "changes": {}, "restart_required": False}
    try:
        if type(test) is not bool or type(confirm) is not bool:
            raise _network.Refusal("test and confirm must be booleans")
        current = _network.inventory(instance_name, standalone=True)
        plan = _network.binding_plan(current, bindings, instance_id)
        if plan["changes"] and not test:
            if not confirm:
                raise _network.Refusal("Preview with test=True; changing bindings requires confirm=True")
            result.update(plan, changes={}, planned_changes=plan["changes"])
            _network.apply_bindings(current, plan, result)
            result.pop("planned_changes")
        result.update(plan, result=True)
    except _network.Refusal as exc:
        result["error"] = str(exc)
    except Exception:
        result["error"] = "Cannot reconcile local SQL Server TCP bindings"
    if result["applied"] is None:
        result["error"] = "Unverified TCP write; inspect inventory and rollback values before restart"
    return result


def set_protocol_settings(settings, instance_id, instance_name="MSSQLSERVER", confirm=False,
                          test=False):
    """Reconcile keep_alive_ms and/or pipe_name on one local standalone engine.

    Pin instance_id from info. Preview returns changes, rollback settings and
    restart_required_if_applied. Changes require confirm=True. No protocol
    enablement, automatic restart or rollback. Check result before applied;
    null applied means the write outcome is uncertain.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_network.set_protocol_settings instance_name=ERP instance_id=MSSQL15.ERP 'settings={keep_alive_ms: 45000}' test=True
    """
    result = {"result": False, "applied": False, "changes": {}, "restart_required": False}
    try:
        if type(test) is not bool or type(confirm) is not bool:
            raise _network.Refusal("test and confirm must be booleans")
        current = _network.protocol_inventory(instance_name)
        plan = _network.protocol_plan(current, settings, instance_id)
        if plan["changes"] and not test:
            if not confirm:
                raise _network.Refusal("Preview with test=True; changing settings requires confirm=True")
            result.update(plan, changes={}, planned_changes=plan["changes"])
            _network.apply_protocol_settings(current, plan, result)
            result.pop("planned_changes")
        result.update(plan, result=True)
    except _network.Refusal as exc:
        result["error"] = str(exc)
    except FileNotFoundError:
        result["error"] = "Unsupported registry layout: missing required SQL network key or value"
    except PermissionError:
        result["error"] = "Access denied to the local SQL Server registry configuration"
    except Exception:
        result["error"] = "Cannot reconcile local SQL Server protocol settings"
    if result["applied"] is None:
        result["error"] = "Unverified protocol write; inspect inventory and rollback before restart"
    return result


_LISTENER_COLUMNS = (
    "listener_id", "ip_address", "port", "type", "type_desc", "state", "state_desc", "start_time"
)
_LISTENER_SQL = (
    "SELECT " + ", ".join(_LISTENER_COLUMNS) + " FROM sys.dm_tcp_listener_states ORDER BY listener_id"
)


def listeners(instance_name="MSSQLSERVER"):
    """Return result, instance_name and TCP listeners reported by the local SQL instance.

    Each row includes the listener ID, IP address, port, type and state codes
    and descriptions, and ISO start time when available. This snapshot does
    not test reachability or determine whether configuration needs a restart.
    Requires VIEW SERVER STATE on SQL Server 2019 or VIEW SERVER SECURITY STATE
    on SQL Server 2022 and later. Failures return result false and a safe error.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_network.listeners instance_name=MSSQLSERVER
    """
    try:
        with _closing(_connection.connect(instance_name, __pillar__)) as session:
            with _closing(session.cursor()) as cursor:
                cursor.execute(_LISTENER_SQL)
                rows = list(_sql.iter_rows(cursor, _LISTENER_COLUMNS))
    except Exception as exc:
        error = "Cannot read local SQL Server TCP listeners"
        if isinstance(exc, _odbc.ODBCError) and exc.classification == "permission_denied":
            error = "Permission denied reading sys.dm_tcp_listener_states"
        return {"result": False, "error": error}
    return {"result": True, "instance_name": instance_name, "listeners": rows}
