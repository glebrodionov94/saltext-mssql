"""Local TCP endpoints for availability groups and Service Broker."""

from ipaddress import ip_address

from saltext.mssql.utils import _ha as ha

_TYPES = {"DatabaseMirroring": "DATABASE_MIRRORING", "ServiceBroker": "SERVICE_BROKER"}


def _address(value):
    if value == "ALL":
        return value
    if not isinstance(value, str) or "%" in value:
        raise ha.Refusal("Use ALL or a literal IP address")
    address = ip_address(value)
    return "ALL" if address.is_unspecified else str(address)


def _tcp(port, address):
    if address == "ALL":
        binding = "ALL"
    elif ":" in address:
        binding = f"('{address}')"
    else:
        binding = f"({address})"
    return f"AS TCP (LISTENER_PORT = {port}, LISTENER_IP = {binding})"


_MIRRORING = """(
        EXISTS (SELECT 1 FROM sys.availability_groups)
        OR EXISTS (SELECT 1 FROM sys.database_mirroring WHERE mirroring_guid IS NOT NULL)
        OR EXISTS (SELECT 1 FROM sys.database_mirroring_witnesses)
        OR EXISTS (SELECT 1 FROM sys.databases WHERE group_database_id IS NOT NULL)
)"""
_BROKER = "EXISTS (SELECT 1 FROM sys.dm_broker_connections)"


def _require_unused(current):
    if current.get("in_use") != 0:
        raise ha.Refusal("Cannot exclude endpoint dependencies")


def _guard(current, disruptive, raw_address):
    # HA writes autocommit. Check the original snapshot in the DDL batch too.
    address = "IS NULL" if raw_address is None else "= " + ha.literal(raw_address)
    if not current.get("owner"):
        raise ha.Refusal("Cannot verify endpoint owner")
    dependencies = _BROKER if current["endpoint_type"] == "SERVICE_BROKER" else _MIRRORING
    unused = f"AND NOT {dependencies}" if disruptive else ""
    return f"""IF NOT EXISTS (
        SELECT 1 FROM sys.endpoints e JOIN sys.tcp_endpoints t ON e.endpoint_id = t.endpoint_id
        WHERE e.endpoint_id = {current['endpoint_id']}
          AND CONVERT(varbinary(256), e.name) = CONVERT(varbinary(256), {ha.literal(current['name'])})
          AND e.type_desc = {ha.literal(current['endpoint_type'])}
          AND e.state_desc = {ha.literal(current['state'])} AND t.port = {current['port']}
          AND t.ip_address {address}
          AND SUSER_NAME(e.principal_id) = {ha.literal(current['owner'])}
          {unused}
    ) THROW 51000, 'Endpoint changed or dependencies detected', 1;
"""


def read(conn, name, dropped_id=None, endpoint_type=None):
    dependencies = _BROKER if endpoint_type == "ServiceBroker" else _MIRRORING
    usage = f"CASE WHEN {dependencies} THEN 1 ELSE 0 END AS in_use," if endpoint_type else ""
    lookup = "e.name = ?"
    params = [name]
    if dropped_id is not None:
        lookup += " OR e.endpoint_id = ?"
        params.append(dropped_id)
    current = ha.one(
        conn,
        f"""SELECT e.name, e.endpoint_id, e.type_desc AS endpoint_type, e.state_desc AS state,
                  {usage}
                  t.port, t.ip_address, m.role_desc AS mirroring_role,
                  b.is_message_forwarding_enabled AS forwarding,
                  b.message_forwarding_size AS forwarding_size,
                  SUSER_NAME(e.principal_id) AS owner
           FROM sys.endpoints e
           LEFT JOIN sys.tcp_endpoints t ON e.endpoint_id = t.endpoint_id
           LEFT JOIN sys.database_mirroring_endpoints m ON e.endpoint_id = m.endpoint_id
           LEFT JOIN sys.service_broker_endpoints b ON e.endpoint_id = b.endpoint_id
           WHERE {lookup}""",
        *params,
        required=("name", "endpoint_id", "endpoint_type", "state", "port", "ip_address",
                  "owner", "mirroring_role", "forwarding", "forwarding_size")
                 + (("in_use",) if endpoint_type else ()),
    )
    if current is not None and current.get("name") != name:
        raise ha.Refusal("Cannot verify exact endpoint name")
    return current


def options(endpoint_type="DatabaseMirroring", port=None, ip_address=None, state=None,
            forwarding=None, forwarding_size=None):
    if endpoint_type not in _TYPES:
        raise ha.Refusal("endpoint_type must be DatabaseMirroring or ServiceBroker")
    broker = endpoint_type == "ServiceBroker"
    desired = {}
    if port is not None:
        desired["port"] = ha.number(port, "port")
    if ip_address is not None:
        desired["ip_address"] = _address(ip_address)
    if state is not None:
        desired["state"] = ha.choice(state, ("STARTED", "STOPPED", "DISABLED"), "state")
    if forwarding is not None or forwarding_size is not None:
        if not broker or (forwarding is not None and type(forwarding) is not bool):
            raise ha.Refusal("Only ServiceBroker supports boolean forwarding and forwarding_size")
        if forwarding is not None:
            desired["forwarding"] = forwarding
        if forwarding_size is not None:
            desired["forwarding_size"] = ha.number(forwarding_size, "forwarding_size", 1, 2147483647)
    return desired


def plan(
    conn,
    caps,
    name,
    ensure,
    endpoint_type="DatabaseMirroring",
    port=None,
    ip_address=None,
    state=None,
    forwarding=None,
    forwarding_size=None,
    allow_disruption=False,
):
    quoted = ha.identifier(name)
    dropped_id = caps.get("_endpoint_dropped_id")
    current = read(conn, name, dropped_id, None if ensure == "info" else endpoint_type)
    if dropped_id is not None and current is not None and current.get("endpoint_id") != dropped_id:
        raise ha.Refusal("Another endpoint replaced the dropped endpoint")
    raw_address = None
    if current is not None:
        raw_address = current["ip_address"]
        current["ip_address"] = "ALL" if raw_address is None else _address(raw_address)
    result = ha.Plan(current)
    if ensure == "info":
        return result
    if type(allow_disruption) is not bool:
        raise ha.Refusal("allow_disruption must be a boolean")
    if endpoint_type not in _TYPES:
        raise ha.Refusal("endpoint_type must be DatabaseMirroring or ServiceBroker")
    kind = _TYPES[endpoint_type]
    if current and current["endpoint_type"] != kind:
        raise ha.Refusal("An endpoint of another type already uses this name")
    if current is not None:
        if caps.get("_endpoint_created") and kind == "DATABASE_MIRRORING":
            if current.get("mirroring_role") != "ALL":
                raise ha.Refusal("Cannot verify created endpoint role ALL")
        ha.number(current.get("endpoint_id"), "endpoint_id", 1, 2147483647)
        ha.number(current.get("port"), "port")
        if current.get("state") not in ("STARTED", "STOPPED", "DISABLED"):
            raise ha.Refusal("Cannot verify endpoint state")
    # The HA executor reuses this invocation's capabilities for readback only.
    expected = caps.get("_endpoint_expected")
    if expected is not None and (
        current is None or any(current.get(key) != value for key, value in expected.items())
    ):
        raise ha.Refusal("Endpoint identity or unmanaged properties changed during ALTER")
    if ensure == "absent":
        if current:
            if current["state"] == "STARTED":
                raise ha.Refusal("Explicitly stop the endpoint before removal")
            _require_unused(current)
            caps["_endpoint_dropped_id"] = current["endpoint_id"]
            result.remove(_guard(current, True, raw_address) + f"DROP ENDPOINT {quoted}")
        return result
    broker = kind == "SERVICE_BROKER"
    desired = options(endpoint_type, port, ip_address, state, forwarding, forwarding_size)
    if not current:
        other = ha.one(conn, "SELECT name FROM sys.endpoints WHERE type_desc = ?", kind, required=("name",))
        if other:
            raise ha.Refusal("An endpoint of this type already exists")
        desired.setdefault("port", 4022 if broker else 5022)
        desired.setdefault("ip_address", "ALL")
        desired.setdefault("state", "STARTED")
    broker_options = []
    if "forwarding" in desired:
        broker_options.append("MESSAGE_FORWARDING = " + ("ENABLED" if forwarding else "DISABLED"))
    if "forwarding_size" in desired:
        broker_options.append(f"MESSAGE_FORWARD_SIZE = {forwarding_size}")
    if not current:
        payload = ["AUTHENTICATION = WINDOWS NEGOTIATE", "ENCRYPTION = REQUIRED ALGORITHM AES"]
        payload.extend(broker_options if broker else ["ROLE = ALL"])
        caps["_endpoint_created"] = True
        result.create(
            desired,
            f"CREATE ENDPOINT {quoted} STATE = {desired['state']} "
            f"{_tcp(desired['port'], desired['ip_address'])} FOR {kind} ({', '.join(payload)})",
        )
        return result
    for key, value in desired.items():
        result.change(key, current[key], value)
    if not result.changes:
        return result
    caps["_endpoint_expected"] = {
        key: value for key, value in current.items() if key not in desired and key != "in_use"
    }
    params = []
    rebind = bool({"ip_address", "port"} & result.changes.keys())
    disruptive = rebind or ("state" in result.changes and desired["state"] != "STARTED")
    if disruptive:
        if allow_disruption is not True:
            raise ha.Pending("Stopping or rebinding an endpoint requires allow_disruption=True")
        _require_unused(current)
    if "state" in result.changes:
        params.append("STATE = " + desired["state"])
    if rebind:
        params.append(_tcp(desired.get("port", current["port"]), desired.get("ip_address", current["ip_address"])))
    if {"forwarding", "forwarding_size"} & result.changes.keys():
        params.append(f"FOR SERVICE_BROKER ({', '.join(broker_options)})")
    sql = f"ALTER ENDPOINT {quoted} " + " ".join(params)
    result.statements.append(_guard(current, disruptive, raw_address) + sql)
    return result


def settings(row):
    kind = next((name for name, sql in _TYPES.items() if sql == row["endpoint_type"]), None)
    if not kind:
        return {}
    values = dict(endpoint_type=kind, ip_address=row["ip_address"], port=row["port"], state=row["state"])
    if kind == "ServiceBroker":
        if row["forwarding"] is not None:
            values["forwarding"] = bool(row["forwarding"])
        if row["forwarding_size"]:
            values["forwarding_size"] = row["forwarding_size"]
    return values
