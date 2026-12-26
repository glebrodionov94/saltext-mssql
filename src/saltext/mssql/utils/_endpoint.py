"""Local TCP endpoints for availability groups and Service Broker."""

from ipaddress import ip_address

from saltext.mssql.utils import _ha as ha

_TYPES = {"DatabaseMirroring": "DATABASE_MIRRORING", "ServiceBroker": "SERVICE_BROKER"}


def _address(value):
    if value == "ALL":
        return value
    if not isinstance(value, str) or "%" in value:
        raise ValueError("Use ALL or a literal IP address")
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


def read(conn, name):
    current = ha.one(
        conn,
        """SELECT e.name, e.type_desc AS endpoint_type, e.state_desc AS state,
                  t.port, t.ip_address, m.role_desc AS mirroring_role,
                  b.is_message_forwarding_enabled AS forwarding,
                  b.message_forwarding_size AS forwarding_size,
                  SUSER_NAME(e.principal_id) AS owner
           FROM sys.endpoints e
           LEFT JOIN sys.tcp_endpoints t ON e.endpoint_id = t.endpoint_id
           LEFT JOIN sys.database_mirroring_endpoints m ON e.endpoint_id = m.endpoint_id
           LEFT JOIN sys.service_broker_endpoints b ON e.endpoint_id = b.endpoint_id
           WHERE e.name = ?""",
        name,
    )
    if current:
        address = current["ip_address"]
        current["ip_address"] = "ALL" if address is None else _address(address)
    return current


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
    current = read(conn, name)
    result = ha.Plan(current)
    if ensure == "info":
        return result
    if endpoint_type not in _TYPES:
        raise ValueError("endpoint_type must be DatabaseMirroring or ServiceBroker")
    kind = _TYPES[endpoint_type]
    if current and current["endpoint_type"] != kind:
        raise ValueError("An endpoint of another type already uses this name")
    if ensure == "absent":
        if current:
            result.remove(f"DROP ENDPOINT {quoted}")
        return result
    broker = kind == "SERVICE_BROKER"
    desired = {}
    if port is not None:
        desired["port"] = ha.number(port, "port")
    if ip_address is not None:
        desired["ip_address"] = _address(ip_address)
    if state is not None:
        desired["state"] = ha.choice(state, ("STARTED", "STOPPED", "DISABLED"), "state")
    if forwarding is not None or forwarding_size is not None:
        if not broker or (forwarding is not None and type(forwarding) is not bool):
            raise ValueError("Only ServiceBroker supports boolean forwarding and forwarding_size")
        if forwarding is not None:
            desired["forwarding"] = forwarding
        if forwarding_size is not None:
            desired["forwarding_size"] = ha.number(forwarding_size, "forwarding_size", 1, 2147483647)
    if not current:
        other = ha.one(conn, "SELECT name FROM sys.endpoints WHERE type_desc = ?", kind)
        if other:
            raise ValueError(f"An endpoint of this type already exists: {other['name']}")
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
    params = []
    rebind = bool({"ip_address", "port"} & result.changes.keys())
    if (rebind or desired.get("state", "STARTED") != "STARTED") and allow_disruption is not True:
        raise ValueError("Stopping or rebinding an endpoint requires allow_disruption=True")
    if "state" in result.changes:
        params.append("STATE = " + desired["state"])
    if rebind:
        params.append(_tcp(desired.get("port", current["port"]), desired.get("ip_address", current["ip_address"])))
    if {"forwarding", "forwarding_size"} & result.changes.keys():
        params.append(f"FOR SERVICE_BROKER ({', '.join(broker_options)})")
    result.statements.append(f"ALTER ENDPOINT {quoted} " + " ".join(params))
    return result
