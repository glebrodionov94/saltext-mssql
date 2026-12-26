"""Plan local WSFC availability group changes without connecting to any partner."""

import re
from ipaddress import ip_address
from ipaddress import ip_interface

from saltext.mssql.utils import _ha as ha

_MODES = ("SYNCHRONOUS_COMMIT", "ASYNCHRONOUS_COMMIT")
_BACKUPS = ("PRIMARY", "SECONDARY_ONLY", "SECONDARY", "NONE")
_HOST = re.compile(r"[A-Za-z0-9_](?:[A-Za-z0-9_-]{0,61}[A-Za-z0-9_])?")


def cluster_group(conn, name):
    ha.identifier(name)
    return ha.one(conn, "SELECT group_id FROM sys.availability_groups_cluster WHERE name = ?", name)


def local_group(conn, caps, name):
    ha.identifier(name)
    features = "g.basic_features, g.is_distributed" if caps["major"] >= 13 else "0 AS basic_features, 0 AS is_distributed"
    cluster = "g.cluster_type" if caps["major"] >= 14 else "0 AS cluster_type"
    contained = "g.is_contained" if caps["major"] >= 16 else "0 AS is_contained"
    return ha.one(
        conn,
        f"""SELECT g.name, g.group_id, s.role_desc AS local_role, {features}, {cluster}, {contained},
                   g.automated_backup_preference_desc AS backup_preference,
                   g.failure_condition_level, g.health_check_timeout
            FROM sys.availability_groups g
            LEFT JOIN sys.dm_hadr_availability_replica_states s
              ON g.group_id = s.group_id AND s.is_local = 1
            WHERE g.name = ?""",
        name,
    )


def require_role(current, role="PRIMARY"):
    if not current or current["local_role"] != role:
        raise ValueError(f"Operation requires the local {role} replica")
    if current["cluster_type"] != 0 or current["is_distributed"] or current["is_contained"]:
        raise ValueError("Only regular WSFC availability groups are supported")


def _url(value):
    match = re.fullmatch(r"(?i:tcp)://([^/:]+):([0-9]{1,5})", value) if isinstance(value, str) else None
    if not match or len(value) > 256 or not all(_HOST.fullmatch(p) for p in match[1].split(".")):
        raise ValueError("Use a TCP://hostname:port endpoint URL")
    port = ha.number(int(match[2]), "endpoint port")
    return f"TCP://{match[1].lower()}:{port}"


def _check_local_endpoint(conn, url):
    row = ha.one(
        conn,
        """SELECT t.port FROM sys.database_mirroring_endpoints e
           JOIN sys.tcp_endpoints t ON e.endpoint_id = t.endpoint_id
           WHERE e.state_desc = 'STARTED' AND e.role_desc IN ('ALL', 'PARTNER')""",
    )
    if not row or row["port"] != int(url.rsplit(":", 1)[1]):
        raise ValueError("A started local mirroring endpoint must match the endpoint URL port")


def _replica(conn, caps, group, name):
    seeding = "r.seeding_mode_desc" if caps["major"] >= 13 else "'MANUAL'"
    row = ha.one(
        conn,
        f"""SELECT r.replica_server_name AS name, r.endpoint_url,
                   r.availability_mode_desc AS availability_mode,
                   r.failover_mode_desc AS failover_mode, r.backup_priority,
                   {seeding} AS seeding_mode
            FROM sys.availability_replicas r
            JOIN sys.availability_groups g ON r.group_id = g.group_id
            WHERE g.name = ? AND r.replica_server_name = ?""",
        group, name,
    )
    if row and row["endpoint_url"]:
        row["endpoint_url"] = row["endpoint_url"].lower().replace("tcp://", "TCP://", 1)
    return row


def _replica_fields(caps, current, local, endpoint_url, availability_mode, failover_mode,
                    seeding_mode, backup_priority):
    fields = {}
    if endpoint_url is not None:
        fields["endpoint_url"] = _url(endpoint_url)
    if availability_mode is not None:
        fields["availability_mode"] = ha.choice(availability_mode, _MODES, "availability mode")
    if failover_mode is not None:
        fields["failover_mode"] = ha.choice(failover_mode, ("AUTOMATIC", "MANUAL"), "failover mode")
    if seeding_mode is not None:
        if caps["major"] < 13:
            raise ValueError("Explicit seeding mode requires SQL Server 2016 or later")
        fields["seeding_mode"] = ha.choice(seeding_mode, ("AUTOMATIC", "MANUAL"), "seeding mode")
    if backup_priority is not None:
        fields["backup_priority"] = ha.number(backup_priority, "backup_priority", 0, 100)
    if not current:
        if not endpoint_url:
            raise ValueError("Creating a group or replica requires endpoint_url")
        fields.setdefault("availability_mode", "SYNCHRONOUS_COMMIT")
        fields.setdefault("failover_mode", "MANUAL")
        if caps["major"] >= 13:
            fields.setdefault("seeding_mode", "MANUAL")
    effective = {**(current or {}), **fields}
    if effective["availability_mode"] not in _MODES:
        raise ValueError("Configuration-only replicas are unsupported")
    if effective["failover_mode"] == "AUTOMATIC":
        if effective["availability_mode"] != "SYNCHRONOUS_COMMIT" or (local and caps["fci"]):
            raise ValueError("Automatic failover requires synchronous commit and a non-FCI replica")
    return fields


def _assignment(key, value):
    if key == "endpoint_url":
        value = ha.literal(value)
    if key == "backup_preference":
        key = "automated_backup_preference"
    return f"{key.upper()} = {value}"


def _spec(name, fields):
    options = ", ".join(_assignment(key, value) for key, value in fields.items())
    return f"{ha.literal(name)} WITH ({options})"


def _update_replica(plan, group, name, current, fields, prefix=""):
    # SQL accepts a single MODIFY option at a time. Leave AUTOMATIC before
    # switching to asynchronous commit, and become synchronous before AUTOMATIC.
    order = list(fields)
    if fields.get("failover_mode") == "MANUAL":
        order.remove("failover_mode")
        order.insert(0, "failover_mode")
    for key in order:
        sql = f"ALTER AVAILABILITY GROUP {ha.identifier(group)} MODIFY REPLICA ON "
        plan.change(prefix + key, current[key], fields[key], sql + _spec(name, {key: fields[key]}))


def group(
    conn, caps, name, ensure, endpoint_url=None, availability_mode=None, failover_mode=None,
    seeding_mode=None, backup_priority=None, basic=None, backup_preference=None,
    failure_condition_level=None, health_check_timeout=None,
):
    quoted = ha.identifier(name)
    current = local_group(conn, caps, name)
    plan = ha.Plan(current)
    if ensure == "info":
        return plan
    if ensure == "joined":
        if current:
            require_role(current, "SECONDARY")
        elif cluster_group(conn, name):
            plan.create({"local_role": "SECONDARY"}, f"ALTER AVAILABILITY GROUP {quoted} JOIN")
            plan.action = "join"
        else:
            raise ValueError("Wait for the availability group to appear in the WSFC cluster")
        return plan
    if current:
        require_role(current)
    elif cluster_group(conn, name):
        raise ValueError("Group exists in WSFC but is not hosted locally")
    if ensure == "absent":
        if current:
            plan.remove(f"DROP AVAILABILITY GROUP {quoted}")
        return plan
    if basic is not None and type(basic) is not bool:
        raise ValueError("basic must be a boolean")
    if current and basic is not None and basic != bool(current["basic_features"]):
        raise ValueError("Basic mode cannot be changed in place")
    if basic is None:
        basic = bool(current["basic_features"]) if current else caps["engine"] == 2
    if (basic and caps["major"] < 13) or (not basic and caps["engine"] == 2):
        raise ValueError("This SQL Server version or edition does not support the requested AG type")
    options = {}
    if backup_preference is not None:
        options["backup_preference"] = ha.choice(backup_preference, _BACKUPS, "backup preference")
        if basic and options["backup_preference"] != "PRIMARY":
            raise ValueError("Basic groups only support primary backups")
    if failure_condition_level is not None:
        options["failure_condition_level"] = ha.number(failure_condition_level, "failure_condition_level", 1, 5)
    if health_check_timeout is not None:
        options["health_check_timeout"] = ha.number(health_check_timeout, "health_check_timeout", 15000, 4294967295)
    local = caps["server_name"]
    ha.identifier(local, "local replica")
    existing = _replica(conn, caps, name, local) if current else None
    if current and not existing:
        raise ValueError("Local replica metadata unavailable")
    fields = _replica_fields(caps, existing, True, endpoint_url, availability_mode,
                             failover_mode, seeding_mode, backup_priority)
    if "endpoint_url" in fields:
        _check_local_endpoint(conn, fields["endpoint_url"])
    if not current:
        params = ["BASIC"] if basic else []
        params.extend(_assignment(key, value) for key, value in options.items())
        clause = f" WITH ({', '.join(params)})" if params else ""
        plan.create(
            {"basic": basic, **options, "replica": fields},
            f"CREATE AVAILABILITY GROUP {quoted}{clause} FOR REPLICA ON {_spec(local, fields)}",
        )
    else:
        for key, value in options.items():
            sql = f"ALTER AVAILABILITY GROUP {quoted} SET ({_assignment(key, value)})"
            plan.change(key, current[key], value, sql)
        _update_replica(plan, name, local, existing, fields, "local.")
    return plan


def replica(
    conn, caps, name, ensure, group, endpoint_url=None, availability_mode=None,
    failover_mode=None, seeding_mode=None, backup_priority=None,
):
    ha.identifier(name, "replica name")
    quoted = ha.identifier(group)
    parent = local_group(conn, caps, group)
    current = _replica(conn, caps, group, name)
    plan = ha.Plan(current)
    if ensure == "info":
        return plan
    require_role(parent)
    local = (current or {}).get("name", name).casefold() == caps["server_name"].casefold()
    if ensure == "absent":
        if local:
            raise ValueError("Cannot remove the local primary replica")
        if current:
            plan.remove(f"ALTER AVAILABILITY GROUP {quoted} REMOVE REPLICA ON {ha.literal(name)}")
        return plan
    fields = _replica_fields(caps, current, local, endpoint_url, availability_mode,
                             failover_mode, seeding_mode, backup_priority)
    if local and "endpoint_url" in fields:
        _check_local_endpoint(conn, fields["endpoint_url"])
    if not current:
        if local:
            raise ValueError("The primary replica must already be in the group")
        if parent["basic_features"]:
            count = ha.one(conn, "SELECT COUNT(*) AS n FROM sys.availability_replicas WHERE group_id = ?",
                           parent["group_id"])
            if count["n"] >= 2:
                raise ValueError("A Basic group supports two replicas")
        plan.create(fields, f"ALTER AVAILABILITY GROUP {quoted} ADD REPLICA ON {_spec(name, fields)}")
    else:
        _update_replica(plan, group, name, current, fields)
    return plan


def database(conn, caps, name, ensure, group):
    db = ha.identifier(name, "database")
    quoted = ha.identifier(group)
    parent = local_group(conn, caps, group)
    member = ha.one(
        conn,
        """SELECT d.database_name, d.group_database_id,
                  CASE WHEN db.group_database_id = d.group_database_id THEN 1 ELSE 0 END AS joined
           FROM sys.availability_databases_cluster d
           JOIN sys.availability_groups g ON g.group_id = d.group_id
           LEFT JOIN sys.databases db ON db.name = d.database_name
           WHERE g.name = ? AND d.database_name = ?""",
        group, name,
    )
    plan = ha.Plan(member)
    if ensure == "info":
        return plan
    require_role(parent, "SECONDARY" if ensure == "joined" else "PRIMARY")
    if ensure == "absent":
        if member:
            plan.remove(f"ALTER AVAILABILITY GROUP {quoted} REMOVE DATABASE {db}")
        return plan
    if member and member["joined"]:
        return plan
    local = ha.one(
        conn,
        """SELECT database_id, state_desc, recovery_model_desc, is_read_only,
                  group_database_id, source_database_id, is_auto_close_on
           FROM sys.databases WHERE name = ?""",
        name,
    )
    if not local or local["database_id"] <= 4 or local["source_database_id"] is not None:
        raise ValueError("An existing local user database is required")
    if local["group_database_id"] is not None:
        raise ValueError("The database already belongs to a different availability group")
    if ensure == "joined":
        if not member or local["state_desc"] != "RESTORING":
            raise ValueError("Join requires a group database restored locally WITH NORECOVERY")
        plan.change("joined", False, True, f"ALTER DATABASE {db} SET HADR AVAILABILITY GROUP = {quoted}")
        return plan
    if member:
        raise ValueError("Cluster membership and local database metadata disagree")
    if (local["state_desc"] != "ONLINE" or local["recovery_model_desc"] != "FULL"
            or local["is_read_only"] or local["is_auto_close_on"]):
        raise ValueError("Requires an ONLINE read-write FULL database with AUTO_CLOSE off")
    if parent["basic_features"]:
        count = ha.one(conn, "SELECT COUNT(*) AS n FROM sys.availability_databases_cluster WHERE group_id = ?",
                       parent["group_id"])
        if count["n"]:
            raise ValueError("A Basic group supports one database")
    plan.create({"database": name}, f"ALTER AVAILABILITY GROUP {quoted} ADD DATABASE {db}")
    return plan


def _ip(value):
    if not isinstance(value, str) or "%" in value:
        raise ValueError("Expected IPv4 with prefix or mask, or a literal IPv6 address")
    if ":" in value:
        return str(ip_address(value))
    if "/" not in value:
        raise ValueError("Specify the subnet mask for each IPv4 listener address")
    interface = ip_interface(value)
    return f"{interface.ip}/{interface.netmask}"


def _ip_sql(value):
    return "(" + ", ".join(f"'{part}'" for part in value.split("/")) + ")"


def _listener(conn, group, name):
    current = ha.one(
        conn,
        """SELECT l.listener_id, l.dns_name, l.port, l.is_conformant
           FROM sys.availability_group_listeners l
           JOIN sys.availability_groups g ON g.group_id = l.group_id
           WHERE g.name = ? AND l.dns_name = ?""",
        group, name,
    )
    if current:
        addresses = ha.rows(
            conn,
            """SELECT ip_address, ip_subnet_mask, is_dhcp
               FROM sys.availability_group_listener_ip_addresses WHERE listener_id = ?""",
            current["listener_id"],
        )
        current["dhcp"] = any(row["is_dhcp"] for row in addresses)
        current["addresses"] = sorted(
            _ip(row["ip_address"] + ("/" + row["ip_subnet_mask"] if row["ip_subnet_mask"] else ""))
            for row in addresses if not row["is_dhcp"] and row["ip_address"]
        )
    return current


def listener(conn, caps, name, ensure, group, port=None, addresses=None, dhcp=None):
    if not isinstance(name, str) or not _HOST.fullmatch(name):
        raise ValueError("The listener must be a DNS host label of up to 63 characters")
    prefix = f"ALTER AVAILABILITY GROUP {ha.identifier(group)}"
    dns = ha.literal(name)
    current = _listener(conn, group, name)
    plan = ha.Plan(current)
    if ensure == "info":
        return plan
    require_role(local_group(conn, caps, group))
    if current and not current["is_conformant"]:
        raise ValueError("Nonconformant cluster listeners cannot be managed")
    if ensure == "absent":
        if current:
            plan.remove(f"{prefix} REMOVE LISTENER {dns}")
        return plan
    if port is not None:
        ha.number(port, "listener port")
    if dhcp is not None and type(dhcp) is not bool:
        raise ValueError("dhcp must be a boolean")
    if addresses is not None and (not isinstance(addresses, (list, tuple)) or not addresses or dhcp):
        raise ValueError("Specify a nonempty address list or DHCP, never both")
    wanted = sorted({_ip(value) for value in (addresses or [])})
    if len({ip.split("/")[0] for ip in wanted}) != len(wanted):
        raise ValueError("Conflicting subnet masks for one IP address")
    if not current:
        if dhcp:
            config = "WITH DHCP"
        elif wanted:
            config = "WITH IP (" + ", ".join(_ip_sql(ip) for ip in wanted) + ")"
            config += f", PORT = {port or 1433}"
        else:
            raise ValueError("A new listener requires addresses or dhcp=True")
        plan.create(
            {"addresses": wanted, "port": port or 1433, "dhcp": bool(dhcp)},
            f"{prefix} ADD LISTENER {dns} ({config})",
        )
        if dhcp and port is not None:
            plan.statements.append(f"{prefix} MODIFY LISTENER {dns} (PORT = {port})")
        return plan
    if (dhcp is not None and dhcp != current["dhcp"]) or (wanted and current["dhcp"]):
        raise ValueError("Changing DHCP mode would require recreating the listener")
    missing = sorted(set(wanted) - set(current["addresses"]))
    if missing:
        existing = {ip.split("/")[0] for ip in current["addresses"]}
        if any(ip.split("/")[0] in existing for ip in missing):
            raise ValueError("Changing a listener subnet mask is unsupported")
        plan.change("addresses", current["addresses"], sorted(current["addresses"] + missing))
        for ip in missing:
            plan.statements.append(f"{prefix} MODIFY LISTENER {dns} (ADD IP {_ip_sql(ip)})")
    if port is not None:
        plan.change("port", current["port"], port, f"{prefix} MODIFY LISTENER {dns} (PORT = {port})")
    return plan
