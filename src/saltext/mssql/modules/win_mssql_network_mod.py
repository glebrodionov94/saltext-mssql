"""Inspect SQL TCP listeners and manage local SQL Server network configuration."""

from contextlib import closing as _closing

from saltext.mssql.utils import _connection
from saltext.mssql.utils import _network
from saltext.mssql.utils import _network_scope
from saltext.mssql.utils import _odbc
from saltext.mssql.utils import _operation
from saltext.mssql.utils import _platform
from saltext.mssql.utils import _sql

__virtualname__ = "win_mssql_network"


def __virtual__():
    if not _platform.is_windows():
        return False, "win_mssql_network requires a local Windows Minion"
    return __virtualname__


def info(instance_name="MSSQLSERVER", include_settings=False):
    """Return result, exists and item with id, scope, state and setup metadata.

    IP groups are registry values, not proof of listeners or connectivity.
    include_settings adds standalone plan inputs and metadata.omitted.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_network.info instance_name=MSSQLSERVER
    """
    try:
        if type(include_settings) is not bool:
            raise _network.Refusal("include_settings must be boolean")
        current = (_network.protocol_inventory(instance_name) if include_settings
                   else _network.inventory(instance_name))
        item = {"id": {"instance_id": current["instance_id"]},
                "scope": {"instance_name": current["instance_name"]},
                "state": {"protocols": current["protocols"]},
                "metadata": {k: current[k] for k in ("version", "edition")}}
        if include_settings:
            projection = _network.projection(current)
            item["settings"] = projection["settings"]
            item["metadata"]["omitted"] = projection["omitted"]
        return {"result": True, "exists": True, "item": item}
    except _network.Refusal as exc:
        return {"result": False, "error": str(exc)}
    except Exception:
        return {"result": False, "error": "Cannot read local SQL Server network configuration"}


def plan(settings, instance_name="MSSQLSERVER"):
    """Return a planned delta under plan, noop or failed. Changes are always empty.

    Pass a mapping with keep_alive_ms, pipe_name, listen_on_all_ips or bindings.
    Use IPAll in listen-all mode. Pin each active IPn by its current ip_address
    before requesting enabled, tcp_port or use_dynamic_port: true. This plan never
    writes, controls services, changes firewall rules or probes the network.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_network.plan 'settings={keep_alive_ms: 45000}'
    """
    try:
        _network.validate(settings)
        current = _network.inventory(instance_name, standalone=True)
        changes = _network.diff(current["protocols"], settings)
        return _operation.outcome(
            "planned" if changes else "noop", "Advisory network comparison", _network.delta(changes),
            instance_name=current["instance_name"], instance_id=current["instance_id"],
            applicable=_network.applicable(current, settings), restart_required_if_applied=bool(changes),
        )
    except _network.Refusal as exc:
        return _operation.outcome("failed", str(exc), stage="plan", code="invalid_configuration")
    except Exception:
        return _operation.outcome("failed", "Cannot plan local SQL Server network configuration",
                                  stage="inventory", code="read_failed")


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
    tcp_port or use_dynamic_port: true. Preview returns plan, rollback
    values and service restart impact. Writes require confirm=True; there
    is no automatic restart or rollback. Only applied changes are verified.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_network.set_tcp_bindings instance_name=ERP instance_id=MSSQL15.ERP 'bindings={IP2: {ip_address: 192.0.2.1, tcp_port: 51433}}' test=True
    """
    return _reconcile(instance_name, instance_id, bindings, confirm, test, per_ip=True)


def set_protocol_settings(settings, instance_id, instance_name="MSSQLSERVER", confirm=False,
                          test=False):
    """Reconcile keep_alive_ms and/or pipe_name on one local standalone engine.

    Pin instance_id from info. Preview returns plan, rollback settings and
    restart_required_if_applied. Changes require confirm=True. No protocol
    enablement, automatic restart or rollback. Only applied changes are
    verified. Inspect inventory on uncertain status.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_network.set_protocol_settings instance_name=ERP instance_id=MSSQL15.ERP 'settings={keep_alive_ms: 45000}' test=True
    """
    return _reconcile(instance_name, instance_id, settings, confirm, test, per_ip=False)


def _reconcile(instance_name, instance_id, settings, confirm, test, *, per_ip):
    meta = {"restart_required": False}
    stage = "validation"
    progress = {}
    try:
        if type(test) is not bool or type(confirm) is not bool:
            raise _network.Refusal("test and confirm must be booleans")
        if not isinstance(instance_id, str) or not instance_id:
            raise _network.Refusal("Pin the registered instance_id from network inventory")
        if per_ip:
            _network.validate({"bindings": settings}, per_ip=True)
        else:
            _network.validate(settings, allowed={"keep_alive_ms", "pipe_name"})
        stage = "inventory"
        if per_ip:
            current = _network.inventory(instance_name, standalone=True)
            planner, apply = _network.binding_plan, _network.apply_bindings
        else:
            current = _network.protocol_inventory(instance_name)
            planner, apply = _network.protocol_plan, _network.apply_protocol_settings
        stage = "plan"
        plan = planner(current, settings, instance_id)
        meta.update({k: v for k, v in plan.items() if k != "changes"})
        delta = _network.delta(plan["changes"])
        if not delta:
            return _operation.outcome("noop", "Network settings already match", **meta)
        activation = f"restart {plan['service_name']} separately to activate"
        if test:
            return _operation.outcome("planned", f"Network settings would change; {activation}",
                                      delta, **meta)
        if not confirm:
            return _operation.outcome("failed", "Preview with test=True; changes require confirm=True",
                                      stage="authorization", code="confirmation_required", **meta)
        stage = "preflight"
        apply(current, plan, progress)
        meta["restart_required"] = True
        return _operation.outcome("applied", f"Network settings verified; {activation}", delta, **meta)
    except _network.Refusal as exc:
        code, message = "configuration_refused", str(exc)
    except FileNotFoundError:
        code, message = "unsupported_layout", "Unsupported registry layout: missing required SQL network key or value"
    except PermissionError:
        code, message = "access_denied", "Access denied to the local SQL Server registry configuration"
    except Exception:
        code, message = "provider_error", "Cannot reconcile local SQL Server network settings"
    if progress.get("attempted"):
        meta.update(restart_required=None, planned_changes=delta)
        return _operation.outcome("uncertain", "Unverified write; inspect inventory and rollback before restart",
                                  _network.delta(progress.get("confirmed", {})),
                                  code="unverified_write", stage="write_or_readback", **meta)
    return _operation.outcome("failed", message, stage=stage, code=code, **meta)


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
