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
    row = ha.one(conn, "SELECT group_id FROM sys.availability_groups_cluster WHERE name = ?",
                 name, required=("group_id",))
    if row:
        ha.identifier(row["group_id"], "group ID")
    return row


def local_group(conn, caps, name):
    ha.identifier(name)
    features = "g.basic_features, g.is_distributed" if caps["major"] >= 13 else "0 AS basic_features, 0 AS is_distributed"
    cluster = "g.cluster_type" if caps["major"] >= 14 else "0 AS cluster_type"
    contained = "g.is_contained" if caps["major"] >= 16 else "0 AS is_contained"
    row = ha.one(
        conn,
        f"""SELECT g.name, g.group_id, s.role_desc AS local_role, {features}, {cluster}, {contained},
                   g.automated_backup_preference_desc AS backup_preference,
                   g.failure_condition_level, g.health_check_timeout
            FROM sys.availability_groups g
            LEFT JOIN sys.dm_hadr_availability_replica_states s
              ON g.group_id = s.group_id AND s.is_local = 1
            WHERE g.name = ?""",
        name,
        required=("name", "group_id", "local_role", "basic_features", "is_distributed",
                  "cluster_type", "is_contained", "backup_preference", "failure_condition_level",
                  "health_check_timeout"),
    )
    if row:
        ha.identifier(row["group_id"], "group ID")
        if any(row[key] not in (0, 1) for key in ("basic_features", "is_distributed", "is_contained")):
            raise ha.Refusal("Incomplete availability group flags")
    return row


def require_role(current, role="PRIMARY"):
    if not current or current["local_role"] != role:
        raise ha.Refusal(f"Operation requires the local {role} replica")
    if current["cluster_type"] != 0 or current["is_distributed"] or current["is_contained"]:
        raise ha.Refusal("Only regular WSFC availability groups are supported")


def _url(value):
    match = re.fullmatch(r"(?i:tcp)://([^/:]+):([0-9]{1,5})", value) if isinstance(value, str) else None
    if not match or len(value) > 256 or not all(_HOST.fullmatch(p) for p in match[1].split(".")):
        raise ha.Refusal("Use a TCP://hostname:port endpoint URL")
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
        raise ha.Refusal("A started local mirroring endpoint must match the endpoint URL port")


def _replica(conn, caps, group, name):
    seeding = "r.seeding_mode_desc" if caps["major"] >= 13 else "'MANUAL'"
    row = ha.one(
        conn,
        f"""SELECT r.replica_id, r.replica_server_name AS name, r.endpoint_url,
                   r.availability_mode_desc AS availability_mode,
                   r.failover_mode_desc AS failover_mode, r.backup_priority,
                   {seeding} AS seeding_mode
            FROM sys.availability_replicas r
            JOIN sys.availability_groups g ON r.group_id = g.group_id
            WHERE g.name = ? AND r.replica_server_name = ?""",
        group, name,
        required=("replica_id", "name", "endpoint_url", "availability_mode", "failover_mode",
                  "backup_priority", "seeding_mode"),
    )
    if row:
        ha.identifier(row["replica_id"], "replica ID")
    if row and row["endpoint_url"]:
        row["endpoint_url"] = row["endpoint_url"].lower().replace("tcp://", "TCP://", 1)
    return row


def replica_options(endpoint_url=None, availability_mode=None, failover_mode=None,
                    seeding_mode=None, backup_priority=None):
    fields = {}
    if endpoint_url is not None:
        fields["endpoint_url"] = _url(endpoint_url)
    if availability_mode is not None:
        fields["availability_mode"] = ha.choice(availability_mode, _MODES, "availability mode")
    if failover_mode is not None:
        fields["failover_mode"] = ha.choice(failover_mode, ("AUTOMATIC", "MANUAL"), "failover mode")
    if seeding_mode is not None:
        fields["seeding_mode"] = ha.choice(seeding_mode, ("AUTOMATIC", "MANUAL"), "seeding mode")
    if backup_priority is not None:
        fields["backup_priority"] = ha.number(backup_priority, "backup_priority", 0, 100)
    return fields


def _replica_fields(caps, current, local, endpoint_url, availability_mode, failover_mode,
                    seeding_mode, backup_priority):
    if seeding_mode is not None and caps["major"] < 13:
        raise ha.Refusal("Explicit seeding mode requires SQL Server 2016 or later")
    fields = replica_options(endpoint_url, availability_mode, failover_mode, seeding_mode, backup_priority)
    if not current:
        if not endpoint_url:
            raise ha.Refusal("Creating a group or replica requires endpoint_url")
        fields.setdefault("availability_mode", "SYNCHRONOUS_COMMIT")
        fields.setdefault("failover_mode", "MANUAL")
        if caps["major"] >= 13:
            fields.setdefault("seeding_mode", "MANUAL")
    effective = {**(current or {}), **fields}
    if effective["availability_mode"] not in _MODES:
        raise ha.Refusal("Configuration-only replicas are unsupported")
    if effective["failover_mode"] == "AUTOMATIC":
        if effective["availability_mode"] != "SYNCHRONOUS_COMMIT" or (local and caps["fci"]):
            raise ha.Refusal("Automatic failover requires synchronous commit and a non-FCI replica")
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


def _update_replica(plan, group, name, current, fields):
    # SQL accepts a single MODIFY option at a time. Leave AUTOMATIC before
    # switching to asynchronous commit, and become synchronous before AUTOMATIC.
    order = list(fields)
    if fields.get("failover_mode") == "MANUAL":
        order.remove("failover_mode")
        order.insert(0, "failover_mode")
    for key in order:
        sql = f"ALTER AVAILABILITY GROUP {ha.identifier(group)} MODIFY REPLICA ON "
        plan.change(key, current[key], fields[key], sql + _spec(name, {key: fields[key]}))


def group_options(basic=None, backup_preference=None, failure_condition_level=None, health_check_timeout=None):
    if basic is not None and type(basic) is not bool:
        raise ha.Refusal("basic must be a boolean")
    options = {}
    if backup_preference is not None:
        options["backup_preference"] = ha.choice(backup_preference, _BACKUPS, "backup preference")
        if basic and options["backup_preference"] != "PRIMARY":
            raise ha.Refusal("Basic groups only support primary backups")
    if failure_condition_level is not None:
        options["failure_condition_level"] = ha.number(failure_condition_level, "failure_condition_level", 1, 5)
    if health_check_timeout is not None:
        options["health_check_timeout"] = ha.number(health_check_timeout, "health_check_timeout", 15000, 4294967295)
    return options


def group(
    conn, caps, name, ensure, endpoint_url=None, availability_mode=None, failover_mode=None,
    seeding_mode=None, backup_priority=None, basic=None, backup_preference=None,
    failure_condition_level=None, health_check_timeout=None,
):
    quoted = ha.identifier(name)
    current = local_group(conn, caps, name)
    plan = ha.Plan(current, parent=current)
    if ensure == "info":
        if current:
            plan.local = _replica(conn, caps, name, caps["server_name"])
        return plan
    if not current:
        plan.cluster = cluster_group(conn, name)
    if ensure == "joined":
        if current:
            require_role(current, "SECONDARY")
        elif plan.cluster:
            plan.create({"local_role": "SECONDARY"}, f"ALTER AVAILABILITY GROUP {quoted} JOIN")
            plan.action = "join"
        else:
            raise ha.Refusal("Wait for the availability group to appear in the WSFC cluster")
        return plan
    if current:
        require_role(current)
    elif plan.cluster:
        raise ha.Pending("Group exists in WSFC but is not hosted locally")
    if ensure == "absent":
        if current:
            plan.remove(f"DROP AVAILABILITY GROUP {quoted}")
        return plan
    if basic is not None and type(basic) is not bool:
        raise ha.Refusal("basic must be a boolean")
    if current and basic is not None and basic != bool(current["basic_features"]):
        raise ha.Refusal("Basic mode cannot be changed in place")
    if basic is None:
        basic = bool(current["basic_features"]) if current else caps["engine"] == 2
    if (basic and caps["major"] < 13) or (not basic and caps["engine"] == 2):
        raise ha.Refusal("This SQL Server version or edition does not support the requested AG type")
    options = group_options(basic, backup_preference, failure_condition_level, health_check_timeout)
    local = caps["server_name"]
    ha.identifier(local, "local replica")
    existing = _replica(conn, caps, name, local) if current else None
    plan.local = existing
    if current and not existing:
        raise ha.Refusal("Local replica metadata unavailable")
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
        _update_replica(plan, name, local, existing, fields)
    return plan


def replica(
    conn, caps, name, ensure, group, endpoint_url=None, availability_mode=None,
    failover_mode=None, seeding_mode=None, backup_priority=None,
):
    ha.identifier(name, "replica name")
    quoted = ha.identifier(group)
    parent = local_group(conn, caps, group)
    current = _replica(conn, caps, group, name)
    plan = ha.Plan(current, parent=parent)
    if ensure == "info":
        return plan
    require_role(parent)
    local = (current or {}).get("name", name).casefold() == caps["server_name"].casefold()
    if ensure == "absent":
        if local:
            raise ha.Refusal("Cannot remove the local primary replica")
        if current:
            plan.remove(f"ALTER AVAILABILITY GROUP {quoted} REMOVE REPLICA ON {ha.literal(name)}")
        return plan
    fields = _replica_fields(caps, current, local, endpoint_url, availability_mode,
                             failover_mode, seeding_mode, backup_priority)
    if local and "endpoint_url" in fields:
        _check_local_endpoint(conn, fields["endpoint_url"])
    if not current:
        if local:
            raise ha.Refusal("The primary replica must already be in the group")
        if parent["basic_features"]:
            count = ha.one(conn, "SELECT COUNT(*) AS n FROM sys.availability_replicas WHERE group_id = ?",
                           parent["group_id"])
            if count["n"] >= 2:
                raise ha.Refusal("A Basic group supports two replicas")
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
        """SELECT d.database_name, d.group_database_id, db.database_id, db.create_date,
                  CASE WHEN db.group_database_id = d.group_database_id THEN 1 ELSE 0 END AS joined
           FROM sys.availability_databases_cluster d
           JOIN sys.availability_groups g ON g.group_id = d.group_id
           LEFT JOIN sys.databases db ON db.name = d.database_name
           WHERE g.name = ? AND d.database_name = ?""",
        group, name,
        required=("database_name", "group_database_id", "joined", "database_id", "create_date"),
    )
    if member:
        ha.identifier(member["group_database_id"], "group database ID")
        if member["joined"] not in (0, 1):
            raise ha.Refusal("Incomplete database membership")
    plan = ha.Plan(member, parent=parent)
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
        """SELECT database_id, create_date, state_desc, recovery_model_desc, is_read_only,
                  group_database_id, source_database_id, is_auto_close_on
           FROM sys.databases WHERE name = ?""",
        name,
    )
    plan.local = local
    if not local or local["database_id"] <= 4 or local["source_database_id"] is not None:
        raise ha.Refusal("An existing local user database is required")
    if local["group_database_id"] is not None:
        raise ha.Refusal("The database already belongs to a different availability group")
    if ensure == "joined":
        if not member or local["state_desc"] != "RESTORING":
            raise ha.Refusal("Join requires a group database restored locally WITH NORECOVERY")
        plan.change("joined", False, True, f"ALTER DATABASE {db} SET HADR AVAILABILITY GROUP = {quoted}")
        return plan
    if member:
        raise ha.Refusal("Cluster membership and local database metadata disagree")
    if (local["state_desc"] != "ONLINE" or local["recovery_model_desc"] != "FULL"
            or local["is_read_only"] or local["is_auto_close_on"]):
        raise ha.Refusal("Requires an ONLINE read-write FULL database with AUTO_CLOSE off")
    if parent["basic_features"]:
        count = ha.one(conn, "SELECT COUNT(*) AS n FROM sys.availability_databases_cluster WHERE group_id = ?",
                       parent["group_id"])
        if count["n"]:
            raise ha.Refusal("A Basic group supports one database")
    plan.create({"database": name}, f"ALTER AVAILABILITY GROUP {quoted} ADD DATABASE {db}")
    return plan


def _ip(value):
    if not isinstance(value, str) or "%" in value:
        raise ha.Refusal("Expected IPv4 with prefix or mask, or a literal IPv6 address")
    if ":" in value:
        return str(ip_address(value))
    if "/" not in value:
        raise ha.Refusal("Specify the subnet mask for each IPv4 listener address")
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
        required=("listener_id", "dns_name", "port", "is_conformant"),
    )
    if current:
        ha.identifier(current["listener_id"], "listener ID")
        addresses = ha.rows(
            conn,
            """SELECT ip_address, ip_subnet_mask, is_dhcp
               FROM sys.availability_group_listener_ip_addresses WHERE listener_id = ?""",
            current["listener_id"],
            required=("ip_address", "ip_subnet_mask", "is_dhcp"),
        )
        if not addresses or any(row["is_dhcp"] not in (0, 1) or
                                (not row["is_dhcp"] and not row["ip_address"]) for row in addresses):
            raise ha.Refusal("Incomplete listener addresses")
        current["dhcp"] = any(row["is_dhcp"] for row in addresses)
        current["addresses"] = sorted(
            _ip(row["ip_address"] + ("/" + row["ip_subnet_mask"] if row["ip_subnet_mask"] else ""))
            for row in addresses if not row["is_dhcp"] and row["ip_address"]
        )
    return current


def listener_options(port=None, addresses=None, dhcp=None):
    if port is not None:
        ha.number(port, "listener port")
    if dhcp is not None and type(dhcp) is not bool:
        raise ha.Refusal("dhcp must be a boolean")
    if addresses is not None and (not isinstance(addresses, (list, tuple)) or not addresses or dhcp):
        raise ha.Refusal("Specify a nonempty address list or DHCP, never both")
    wanted = sorted({_ip(value) for value in (addresses or [])})
    if len({ip.split("/")[0] for ip in wanted}) != len(wanted):
        raise ha.Refusal("Conflicting subnet masks for one IP address")
    return wanted


def listener(conn, caps, name, ensure, group, port=None, addresses=None, dhcp=None):
    if not isinstance(name, str) or not _HOST.fullmatch(name):
        raise ha.Refusal("The listener must be a DNS host label of up to 63 characters")
    prefix = f"ALTER AVAILABILITY GROUP {ha.identifier(group)}"
    dns = ha.literal(name)
    current = _listener(conn, group, name)
    plan = ha.Plan(current, parent=local_group(conn, caps, group))
    if ensure == "info":
        return plan
    require_role(plan.parent)
    if current and not current["is_conformant"]:
        raise ha.Refusal("Nonconformant cluster listeners cannot be managed")
    if ensure == "absent":
        if current:
            plan.remove(f"{prefix} REMOVE LISTENER {dns}")
        return plan
    wanted = listener_options(port, addresses, dhcp)
    if not current:
        if dhcp:
            config = "WITH DHCP"
        elif wanted:
            config = "WITH IP (" + ", ".join(_ip_sql(ip) for ip in wanted) + ")"
            config += f", PORT = {port or 1433}"
        else:
            raise ha.Refusal("A new listener requires addresses or dhcp=True")
        plan.create(
            {"addresses": wanted, "port": port or 1433, "dhcp": bool(dhcp)},
            f"{prefix} ADD LISTENER {dns} ({config})",
        )
        if dhcp and port is not None and port != 1433:
            plan.statements.append(f"{prefix} MODIFY LISTENER {dns} (PORT = {port})")
        return plan
    if (dhcp is not None and dhcp != current["dhcp"]) or (wanted and current["dhcp"]):
        raise ha.Refusal("Changing DHCP mode would require recreating the listener")
    missing = sorted(set(wanted) - set(current["addresses"]))
    if missing:
        existing = {ip.split("/")[0] for ip in current["addresses"]}
        if any(ip.split("/")[0] in existing for ip in missing):
            raise ha.Refusal("Changing a listener subnet mask is unsupported")
        plan.change("addresses", current["addresses"], sorted(current["addresses"] + missing))
        for ip in missing:
            plan.statements.append(f"{prefix} MODIFY LISTENER {dns} (ADD IP {_ip_sql(ip)})")
    if port is not None:
        plan.change("port", current["port"], port, f"{prefix} MODIFY LISTENER {dns} (PORT = {port})")
    return plan


def settings(resource, plan, caps):
    """Export only options understood by the corresponding present planner."""
    row = plan.current
    if resource == "listener":
        if not row["is_conformant"]:
            return {}
        values = {"port": row["port"], "dhcp": row["dhcp"]}
        if not row["dhcp"]:
            values["addresses"] = list(row["addresses"])
        return values
    if resource not in ("group", "replica"):
        return {}
    values = {}
    if resource == "group":
        values = {key: row[key] for key in (
            "backup_preference", "failure_condition_level", "health_check_timeout")}
        values["basic"] = bool(row["basic_features"])
        row = plan.local
        if not row:
            raise ha.Refusal("Local replica metadata unavailable")
    for key in ("endpoint_url", "availability_mode", "failover_mode", "backup_priority", "seeding_mode"):
        if row[key] is not None and (key != "seeding_mode" or caps["major"] >= 13):
            values[key] = row[key]
    return values


_CHILDREN = {
    "replica": ("availability_replicas", "replica_id", "replica_server_name"),
    "database": ("availability_databases_cluster", "group_database_id", "database_name"),
    "listener": ("availability_group_listeners", "listener_id", "dns_name"),
}


def guard(resource, name, group, plan):
    """Bind name-based DDL to the last observed identities in the same batch."""
    parent = plan.parent or plan.cluster
    if not parent:
        if resource == "group" and plan.action == "create":
            return ""
        raise ha.Refusal("Missing group identity")
    gid = parent["group_id"]
    ha.identifier(gid)
    ag = ha.literal(group or name)
    if plan.cluster:
        checks = [f"EXISTS (SELECT 1 FROM sys.availability_groups_cluster WHERE name={ag} "
                  f"AND group_id={ha.literal(gid)})",
                  f"NOT EXISTS (SELECT 1 FROM sys.availability_groups WHERE name={ag})"]
    else:
        checks = ["EXISTS (SELECT 1 FROM sys.availability_groups g "
                  "JOIN sys.dm_hadr_availability_replica_states s ON g.group_id=s.group_id "
                  f"WHERE g.name={ag} AND g.group_id={ha.literal(gid)} AND s.is_local=1 "
                  f"AND s.role_desc={ha.literal(parent['local_role'])})"]
    child = plan.local if resource == "group" else plan.current
    if child:
        table, key, column = _CHILDREN["replica" if resource == "group" else resource]
        ha.identifier(child[key])
        target = child["name"] if resource == "group" else name
        checks.append(f"EXISTS (SELECT 1 FROM sys.{table} WHERE group_id={ha.literal(gid)} "
                      f"AND {key}={ha.literal(child[key])} AND {column}={ha.literal(target)})")
    if resource == "database" and (plan.local or plan.current):
        db = plan.local or plan.current
        dbid = ha.number(db["database_id"], "database_id", 5, 2147483647)
        if not db["create_date"]:
            raise ha.Refusal("Missing database identity")
        checks.append(f"EXISTS (SELECT 1 FROM sys.databases WHERE name={ha.literal(name)} "
                      f"AND database_id={dbid} AND CONVERT(datetime2(3), create_date)=CONVERT(datetime2(3), "
                      f"{ha.literal(db['create_date'])}, 126))")
    return "IF NOT (" + " AND ".join(checks) + ") THROW 51000, 'HA identity changed', 1;\n"


def verify_step(resource, before, after):
    """Never accept convergence on a same-name replacement or a lost listener IP."""
    parent = before.parent or before.cluster
    if parent and after.parent and parent["group_id"] != after.parent["group_id"]:
        raise ha.Refusal("Group identity changed")
    if before.action == "drop":
        if after.current and resource in _CHILDREN:
            key = _CHILDREN[resource][1]
            if before.current[key] != after.current[key]:
                raise ha.Refusal("A different HA object occupies the name")
        if resource != "group" and not after.parent:
            raise ha.Refusal("Missing group after removal")
        return
    if not after.parent or not after.current:
        raise ha.Refusal("Missing post-write HA identity")
    if resource in _CHILDREN:
        key = _CHILDREN[resource][1]
        ha.identifier(after.current[key])
        if before.current and before.current[key] != after.current[key]:
            raise ha.Refusal("HA object identity changed")
    if resource == "group" and before.local and (
            not after.local or before.local["replica_id"] != after.local["replica_id"]):
        raise ha.Refusal("Local replica identity changed")
    if resource == "database":
        db = before.local or before.current
        if any(db[key] != after.current[key] for key in ("database_id", "create_date")):
            raise ha.Refusal("Database identity changed")
    if resource == "listener" and before.current:
        old = before.current
        addresses = old["addresses"]
        if "addresses" in before.changes:
            missing = sorted(set(before.changes["addresses"]["new"]) - set(addresses))
            addresses = sorted([*addresses, missing[0]])
        if (after.current["addresses"] != addresses or old["dhcp"] != after.current["dhcp"]
                or ("addresses" in before.changes and old["port"] != after.current["port"])):
            raise ha.Refusal("Unexpected listener address or port change")
