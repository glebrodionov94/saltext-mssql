"""Read AG membership and local replica state together; never query a peer."""

from uuid import UUID

from saltext.mssql.utils import _ha


def snapshot(conn, major, group, database):
    distributed = "g.is_distributed" if major >= 13 else "0"
    cluster = "g.cluster_type" if major >= 14 else "0"
    contained = "g.is_contained" if major >= 16 else "0"
    visibility = ""
    if major >= 16:
        visibility = "AND HAS_PERMS_BY_NAME(NULL, NULL, 'VIEW SERVER PERFORMANCE STATE') = 1"
    return _ha.one(
        conn,
        f"""SELECT g.group_id, g.name AS group_name, {distributed} AS is_distributed,
                   {cluster} AS cluster_type, {contained} AS is_contained,
                   s.replica_id, s.role_desc AS local_role, s.connected_state_desc,
                   r.replica_server_name, a.group_database_id,
                   d.database_id, d.name AS database_name, h.database_state_desc,
                   h.synchronization_state_desc, h.synchronization_health_desc, h.is_suspended
            FROM sys.availability_groups AS g
            JOIN sys.dm_hadr_availability_replica_states AS s
              ON s.group_id = g.group_id AND s.is_local = 1
            JOIN sys.availability_replicas AS r
              ON r.group_id = g.group_id AND r.replica_id = s.replica_id
            JOIN sys.availability_databases_cluster AS a ON a.group_id = g.group_id
            JOIN sys.databases AS d ON d.group_database_id = a.group_database_id
              AND d.replica_id = s.replica_id AND d.name = a.database_name
            JOIN sys.dm_hadr_database_replica_states AS h
              ON h.group_id = g.group_id AND h.replica_id = s.replica_id AND h.is_local = 1
              AND h.group_database_id = a.group_database_id AND h.database_id = d.database_id
            WHERE g.name = ? AND d.name = ? {visibility}""",
        group,
        database,
    )


def result(status, attempts):
    ready = status == "ready"
    return {"result": ready, "ready": ready, "status": status, "attempts": attempts}


def identity(row):
    keys = ("group_id", "replica_id", "group_database_id")
    try:
        ids = tuple(UUID(str(row[key])) for key in keys)
        db_id = _ha.number(row["database_id"], "database_id", 5, 32767)
    except (ValueError, KeyError):
        return None
    if not all(value.int for value in ids):
        return None
    return (*ids, db_id)


def assess(row, caps, group, database, role, pinned):
    if not row:
        return "not_visible"
    current = identity(row)
    if (
        not current
        or (pinned is not None and current != pinned)
        or row["group_name"] != group
        or row["database_name"] != database
        or row["replica_server_name"].casefold() != caps["server_name"].casefold()
    ):
        return "identity_mismatch"
    if row["local_role"] != role:
        return "wrong_role"
    if any(row[key] != 0 for key in ("cluster_type", "is_distributed", "is_contained")):
        return "unsupported"
    if row["connected_state_desc"] != "CONNECTED":
        return "disconnected"
    if row["is_suspended"] != 0 or row["database_state_desc"] != "ONLINE":
        return "unavailable"
    state = row["synchronization_state_desc"]
    health = row["synchronization_health_desc"]
    if state == "SYNCHRONIZED" and health == "HEALTHY":
        return "ready"
    if state == "SYNCHRONIZING" and health in ("HEALTHY", "PARTIALLY_HEALTHY"):
        return "synchronizing"
    return "unavailable"
