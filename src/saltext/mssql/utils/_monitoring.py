"""Bounded local SQL Server samples for Salt beacons."""
import math
import re
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from decimal import Decimal
from threading import BoundedSemaphore

from saltext.mssql.utils import _connection, _health

# Metric name, unit, default inclusive incident threshold.
_METRICS = {
    "instance": ("user_sessions", "sessions", 500),
    "database": ("not_online", "flag", 1),
    "storage": ("allocated", "MiB", 10240),
    "performance": ("runnable_tasks", "tasks", 10),
    "blocking": ("max_blocked_wait", "ms", 30000),
    "transaction_log": ("active_log", "MiB", 1024),
}
_PER_DB = {"database", "storage", "transaction_log"}


def _policy(name, config, defaults):
    opts = dict(instance_name="MSSQLSERVER", beacon_module=name, _beacon_name=name,
                interval=30, **defaults)
    if not isinstance(config, list):
        raise ValueError("Expected a list")
    seen = set()
    for item in config:
        if not isinstance(item, dict) or item.keys() - opts.keys() or seen.intersection(item):
            raise ValueError("Unknown or duplicate beacon option")
        seen.update(item)
        opts.update(item)
    if opts["beacon_module"] != name:
        raise ValueError("Invalid beacon module")
    for key, pattern in (("instance_name", r"[A-Za-z_][A-Za-z0-9_$]{0,15}"),
                         ("_beacon_name", r"[A-Za-z0-9_-]{1,64}")):
        if not isinstance(opts[key], str) or not re.fullmatch(pattern, opts[key]):
            raise ValueError(f"Invalid {key}")
    if type(opts["interval"]) is not int or not 1 <= opts["interval"] <= 86400:
        raise ValueError("Invalid interval")
    return opts


def history_options(name, config, **defaults):
    """Validate Salt metadata and policy for synchronous history readers."""
    opts = _policy(name, config, defaults)
    for key, default in defaults.items():
        value = opts[key]
        if type(default) is bool and type(value) is not bool:
            raise ValueError(f"Expected boolean {key}")
        if type(default) is int and (type(value) is not int or value < 1):
            raise ValueError(f"Expected positive integer {key}")
    database = opts.get("database_name")
    if database is not None and (not isinstance(database, str) or not database.strip()
                                 or len(database) > 128 or "\0" in database):
        raise ValueError("Invalid database name")
    return opts


def _options(kind, config):
    name = "win_mssql_" + kind
    defaults = dict(timeout=5, tag=kind, emit_recovery=True)
    if kind in _health.CHECKS:
        defaults.update(_health.defaults(kind))
    if kind in _PER_DB:
        defaults["databases"] = None
    if kind in _METRICS and kind != "database":
        defaults["threshold"] = _METRICS[kind][2]
    opts = _policy(name, config, defaults)
    if type(opts["emit_recovery"]) is not bool:
        raise ValueError("Invalid recovery flag")
    if not isinstance(opts["tag"], str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", opts["tag"]):
        raise ValueError("Invalid tag")
    for key, limit in (("timeout", 30), ("threshold", 2147483647)):
        value = opts.get(key, 1)
        if type(value) is not int or not 1 <= value <= limit:
            raise ValueError(f"Invalid {key}")
    if kind in _PER_DB:
        dbs = opts["databases"]
        if not isinstance(dbs, list) or not 1 <= len(dbs) <= 32 or any(
            not isinstance(db, str) or not db.strip() or len(db) > 128 or "\0" in db
            for db in dbs
        ) or len(set(dbs)) != len(dbs):
            raise ValueError("Expected 1-32 unique database names")
        opts["databases"] = tuple(sorted(dbs))
    if kind in _health.CHECKS:
        _health.validate(kind, opts)
    return opts


def validate(kind, config):
    try:
        _options(kind, config)
    except ValueError as exc:
        return False, str(exc)
    return True, "Valid monitoring policy"


_QUERIES = {
    "instance": "SELECT 'instance', COUNT_BIG(*) FROM sys.dm_exec_sessions WHERE is_user_process=1",
    "performance": """SELECT 'instance', SUM(CONVERT(bigint, runnable_tasks_count))
                      FROM sys.dm_os_schedulers WHERE status='VISIBLE ONLINE'""",
    "blocking": """SELECT 'instance', COALESCE(MAX(wait_time), 0)
                   FROM sys.dm_exec_requests WHERE blocking_session_id <> 0""",
    "database": "SELECT d.name, CASE WHEN d.state=0 THEN 0 ELSE 1 END FROM sys.databases d",
    "storage": """SELECT d.name, (SELECT SUM(CONVERT(bigint, f.size))/128.0
                  FROM sys.master_files f WHERE f.database_id=d.database_id AND f.type IN (0,1))
                  FROM sys.databases d""",
    "transaction_log": """SELECT d.name, l.active_log_size_mb FROM sys.databases d
                          OUTER APPLY sys.dm_db_log_stats(d.database_id) l""",
}
_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="mssql-monitor")
_SLOTS = BoundedSemaphore(16)


def _sample(kind, opts, pillar):
    sql = _QUERIES.get(kind)
    names = opts.get("databases", ())
    if names:
        sql += " WHERE d.name IN (" + ",".join("?" for _ in names) + ")"
    # Session/request DMVs silently return only this session without server rights.
    if kind == "storage":
        sql = """IF COALESCE(HAS_PERMS_BY_NAME(NULL,NULL,'VIEW ANY DEFINITION'),0) <> 1
                 THROW 50000, 'Metadata permission required', 1;
                 """ + sql
    elif kind in _METRICS and kind != "database":
        sql = """IF COALESCE(HAS_PERMS_BY_NAME(NULL,NULL,CASE WHEN
                 CONVERT(int,SERVERPROPERTY('ProductMajorVersion')) >= 16
                 THEN 'VIEW SERVER PERFORMANCE STATE' ELSE 'VIEW SERVER STATE' END),0) <> 1
                 THROW 50000, 'Monitoring permission required', 1;
                 """ + sql
    timeout = opts["timeout"]
    with closing(_connection.connect(instance_name=opts["instance_name"], pillar=pillar,
                                     timeout=timeout)) as conn:
        conn.timeout = timeout
        with closing(conn.cursor()) as cursor:
            if kind in _health.CHECKS:
                return {"instance": _health.read(cursor, kind, opts)}
            cursor.execute(sql, *names)
            values = {}
            for key, value in cursor.fetchmany(33):
                # Ambiguous observations are not evidence of recovery.
                values[key] = None if key in values else value
            return values


def _metric_value(kind, value):
    if type(value) not in (int, float, Decimal):
        return None
    try:
        number = float(value)
    except (ValueError, OverflowError):
        return None
    if not math.isfinite(number) or number < 0:
        return None
    if kind == "database" and number not in (0, 1):
        return None
    return number


def _submit(kind, opts, salt):
    if not _SLOTS.acquire(blocking=False):
        return None
    try:
        name = opts["instance_name"]
        root = _connection.read_root(salt["pillar.get"])
        pillar = _connection.profile_snapshot(root, name)
        future = _POOL.submit(_sample, kind, opts, pillar)
    except Exception:
        _SLOTS.release()
        return None
    future.add_done_callback(lambda _: _SLOTS.release())
    return future


def _events(kind, opts, states, sample):
    if kind in _health.CHECKS:
        return _health.events(kind, opts, states, sample.get("instance"))
    metric, unit, default = _METRICS[kind]
    threshold = opts.get("threshold", default)
    instance = opts["instance_name"]
    events = []
    for resource in opts.get("databases", ("instance",)):
        value = _metric_value(kind, sample.get(resource))
        incident, unavailable = states.get(resource, (False, False))
        if value is None:
            states[resource] = (incident, True)
            if unavailable:
                continue
            status = "unavailable"
        elif value >= threshold:
            states[resource] = (True, False)
            if incident:
                continue
            status = "incident"
        else:
            states[resource] = (False, False)
            if not (incident or unavailable) or not opts["emit_recovery"]:
                continue
            status = "recovery"
        events.append({"tag": f"{opts['tag']}/{instance}/{status}", "status": status,
                       "instance_name": instance, "resource": resource, "metric": metric,
                       "unit": unit, "threshold": threshold, "value": value})
    return events


def poll(kind, config, context, salt):
    """Only the minion thread accesses Salt objects or updates transition state."""
    try:
        opts = _options(kind, config)
    except ValueError:
        return []
    key = f"mssql.monitor:{kind}:{opts['_beacon_name']}:{opts['instance_name']}"
    entry = context.setdefault(key, {})
    if entry.get("policy") != opts:
        entry.clear()  # Never attribute an old in-flight read to a new filter.
        entry.update(policy=opts, states={})
    future = entry.get("future")
    events = []
    if future is not None:
        if not future.done():
            return []
        try:
            sample = future.result()
        except Exception:
            sample = {}
        events = _events(kind, opts, entry["states"], sample)
    elif "future" in entry:
        # A previous dispatch failed. Its outage may have been deferred to avoid
        # combining the completed sample and the next failed read in one poll.
        events = _events(kind, opts, entry["states"], {})
    entry["future"] = _submit(kind, opts, salt)
    if entry["future"] is None and not events:
        return _events(kind, opts, entry["states"], {})
    return events
