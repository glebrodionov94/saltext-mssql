"""One reviewed, local qualification lane. Never import the wheel on collection."""

import argparse
import getpass
import hashlib
import json
import logging
import os
import re
import sys
import uuid
from contextlib import ExitStack
from contextlib import closing
from importlib.machinery import PathFinder
from importlib.metadata import distribution
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

CI_KEYS = ("CI", "GITHUB_ACTIONS", "GITHUB_EVENT_NAME", "GITHUB_RUN_ID", "RUNNER_NAME")
LANES = (
    "windows",
    "sql",
    "limited",
    "limited-sql",
    "service-down",
    "driver-missing",
    "timeout",
    "statement-timeout",
    "database",
)
YEARS = {"14": 2017, "15": 2019, "16": 2022, "17": 2025}


class Refused(Exception):
    """An invariant or qualification check failed."""


class Unavailable(Exception):
    """Required lab condition not present."""


def require(condition):
    if not condition:
        raise Refused


def write_target(args):
    return rf"{args.host}\{args.instance}@{args.build}"


def guard(args, computer):
    require(args.local_reviewed and not any(k in os.environ for k in CI_KEYS))
    require(args.lane in LANES)
    require(args.host and args.host.casefold() == computer.casefold())
    require(re.fullmatch(r"[A-Za-z0-9_$#]{1,16}", args.instance))
    require(re.fullmatch(r"1[4-7](?:\.[0-9]{1,5}){3}", args.build))
    require(re.fullmatch(r"[0-9a-f]{64}", args.sha256))
    require(args.write_to == (write_target(args) if args.lane == "database" else None))


def verify_server(args, row):
    require(row["machine_name"].casefold() == args.host.casefold())
    require(row["product_version"] == args.build)
    instance = row["instance_name"]
    require(("MSSQLSERVER" if instance is None else instance).upper() == args.instance.upper())


def run(args, action):
    report = {"lane": args.lane, "status": "skipped", "executed": 0, "stage": "gate"}
    if not args.local_reviewed:
        return report
    try:
        require(action(args, report) is True)
    except Unavailable:
        report["status"] = "unavailable"
    except (Exception, KeyboardInterrupt):
        # Never pass through provider text, SQL, credentials, names or tracebacks.
        report["status"] = "failed"
    else:
        report.update(status="passed", executed=1, stage="complete")
    return report


def negative(lane, result):
    require(result.get("result") is False)
    if lane == "driver-missing":
        require(result.get("error") == "Required Microsoft ODBC Driver 18 or 17 not found")
        return
    expected = {
        "timeout": ("HYT00", "HYT01"),
        "service-down": ("08001", "HYT00", "HYT01"),
    }
    require(result.get("sqlstate") in expected[lane])


def lifecycle(fixture, report):
    name = "SaltLab_" + uuid.uuid4().hex
    owned = None

    def step(stage, operation, preview, changes):
        report["stage"] = stage
        require(fixture.identity(name) == owned)
        result = fixture.state(name, operation, preview, owned)
        require(result["result"] is (None if preview and changes else True))
        require(result["changes"] == changes)

    report["cleanup"] = "not-needed"
    step("preview", "present", True, {"database": {"old": None, "new": name}})
    require(fixture.identity(name) is None)
    report["cleanup"] = "manual-review"
    step("create", "present", False, {"database": {"old": None, "new": name}})
    owned = fixture.identity(name)
    require(owned is not None)
    try:
        step("repeat-preview", "present", True, {})
        step("repeat", "present", False, {})
        require(fixture.identity(name) == owned)
    finally:
        previous = report["stage"]
        step("cleanup-preview", "absent", True, {"database": {"old": name, "new": None}})
        step("cleanup", "absent", False, {"database": {"old": name, "new": None}})
        require(fixture.identity(name) is None)
        report.update(cleanup="verified", stage=previous)


def executor(target, args, name, operation, preview, expected):
    """Single-use execution hook for the installed state; never accept arbitrary SQL."""
    used = False

    def execute(statement, *, instance_name, confirm, parameters=None):
        nonlocal used
        require(not used and preview is False and confirm is True)
        require(args.lane == "database" and instance_name == args.instance)
        require(args.local_reviewed and args.write_to == write_target(args))
        require(re.fullmatch(r"SaltLab_[a-f0-9]{32}", name))
        verb = "CREATE" if operation == "present" and expected is None else "DROP"
        require(verb == "CREATE" or (operation == "absent" and expected is not None))
        if verb == "CREATE":
            require(statement == f"CREATE DATABASE [{name}]" and parameters is None)
        else:
            require(statement == f"""
DECLARE @rc int;
EXEC @rc = sys.sp_getapplock @Resource=N'saltext.mssql.lifecycle',
    @LockMode='Exclusive', @LockOwner='Session', @LockTimeout=0;
IF @rc IS NULL OR @rc < 0 THROW 51000, 'Database lifecycle busy', 1;
IF NOT EXISTS (
    SELECT 1 FROM sys.databases d
    JOIN sys.database_recovery_status r ON r.database_id = d.database_id
    WHERE d.name COLLATE Latin1_General_100_BIN2 = ? AND d.database_id = ?
      AND d.create_date = CONVERT(datetime, CONVERT(datetime2(6), ?, 126))
      AND r.database_guid = CONVERT(uniqueidentifier, ?)
) THROW 51000, 'Database identity changed', 1;
-- verified target
DROP DATABASE [{name}];
EXEC sys.sp_releaseapplock @Resource=N'saltext.mssql.lifecycle', @LockOwner='Session';""")
            number, stamp, guid = expected
            require(isinstance(parameters, list) and len(parameters) == 4)
            require(parameters[:2] == [name, number])
            require(parameters[2] == stamp.isoformat())
            require(str(guid).lower() == parameters[3].lower())
        require(target.identity(name) == expected)
        used = True
        target.execute(statement, *parameters) if parameters else target.execute(statement)
        return {"result": True}

    return execute


class Database:
    """Keep the ownership check and DDL on one pinned master connection."""

    def __init__(self, args, api, connection):
        self.args = args
        self.api = api
        self.connection = connection

    def identity(self, name):
        with closing(self.connection.cursor()) as cursor:
            cursor.execute(
                """SELECT d.database_id, d.create_date, r.database_guid,
                          d.state_desc, IIF(d.owner_sid = SUSER_SID(), 1, 0)
                   FROM sys.databases d LEFT JOIN sys.database_recovery_status r
                   ON d.database_id = r.database_id WHERE d.name = ?""",
                name,
            )
            rows = list(cursor)
        if not rows:
            return None
        (row,) = rows
        require(row[0] > 4 and row[1] and row[2] and row[3] == "ONLINE" and row[4] == 1)
        return tuple(row[:3])

    def execute(self, statement, *params):
        with closing(self.connection.cursor()) as cursor:
            cursor.execute(statement, *params)
            while cursor.nextset():
                pass

    def state(self, name, operation, preview, expected):
        from saltext.mssql.states import win_mssql_database_mod as state

        state.__opts__ = {"test": preview}
        state.__salt__ = {
            "win_mssql.database_info": self.api.database_info,
            "win_mssql.execute": executor(self, self.args, name, operation, preview, expected),
        }
        if operation == "present":
            return state.present(name, instance_name=self.args.instance)
        return state.absent(name, instance_name=self.args.instance, allow_drop=True)


def verify_wheel(args):
    # -B prevents writes, not reads from an external bytecode tree.
    require(sys.pycache_prefix is None)
    require(args.wheel.is_absolute())
    wheel = args.wheel.read_bytes()
    require(hashlib.sha256(wheel).hexdigest() == args.sha256)
    root = Path(distribution("saltext.mssql").locate_file("")).resolve()
    package = root / "saltext" / "mssql"
    sources = set()

    def unreadable(_):
        raise Refused

    # Inspect the entire private namespace, including executable caches (-B only
    # prevents writing them). Unlike rglob, walk can fail on unreadable trees.
    for directory, dirs, files in os.walk(root / "saltext", onerror=unreadable):
        base = Path(directory)
        for path in [base, *(base / name for name in dirs + files)]:
            require(path.resolve(strict=True) == path)
        for name in files:
            path = base / name
            require(path.suffix.lower() not in {".pyd", ".pyc", ".so", ".pyo"})
            if path.suffix.lower() == ".py":
                require(path.is_relative_to(package))
                sources.add(path.relative_to(root).as_posix())
    with ZipFile(BytesIO(wheel)) as archive:
        members = [name for name in archive.namelist() if name.lower().endswith(".py")]
        require(sources and len(members) == len(sources) and set(members) == sources)
        for source in sources:
            require((root / source).read_bytes() == archive.read(source))
    # find_spec on a dotted name via importlib.util would execute the parent.
    require(not any(key == "saltext" or key.startswith("saltext.") for key in sys.modules))
    namespace = PathFinder.find_spec("saltext")
    require(namespace is not None and namespace.loader is None)
    spec = PathFinder.find_spec("saltext.mssql", namespace.submodule_search_locations)
    require(spec is not None and spec.origin)
    require(Path(spec.origin).resolve() == package / "__init__.py")
    return package


def local_target(instance):
    if instance.upper() == "MSSQLSERVER":
        return "MSSQLSERVER", "localhost"
    return "MSSQL$" + instance, "localhost\\" + instance


def environment(args, api, report):
    data = api.discover()
    if data["result"] is not True:
        raise Unavailable
    items = data["instances"]
    (target,) = [row for row in items if row["name"].upper() == args.instance.upper()]
    require(target["build"] == args.build)
    edition = target["edition"].split()[0].lower()
    require(edition in {"standard", "enterprise", "developer", "express", "web", "evaluation"})
    driver = f"ODBC Driver {args.driver} for SQL Server"
    report.update(
        year=YEARS[args.build.partition(".")[0]],
        build=args.build,
        edition=edition,
        instance="default" if args.instance.upper() == "MSSQLSERVER" else "named",
        side_by_side=len(items) > 1,
        driver=args.driver,
        trust_lab_certificate=args.trust_lab_certificate,
    )
    if args.lane == "service-down":
        service, server = local_target(args.instance)
        require(target["name"].isascii())
        for field, value in (("service_name", service), ("server", server)):
            require(target[field].isascii() and target[field].upper() == value.upper())
        require(isinstance(target["instance_id"], str) and target["instance_id"].strip())
        for field in ("instance_id", "service_name", "server"):
            require(sum(row[field].upper() == target[field].upper() for row in items) == 1)
        if not target.get("endpoints") or target["endpoints"].get("shared_memory") is not True:
            raise Unavailable
    expected = "stopped" if args.lane == "service-down" else "running"
    if target.get("service_state") != expected:
        raise Unavailable
    if args.lane == "driver-missing":
        if data["driver_status"] == "unavailable" or driver in data["odbc_drivers"]:
            raise Unavailable
    else:
        version = data["driver_versions"].get(driver)
        if not version or not re.fullmatch(r"[0-9]+(?:\.[0-9]+){3}", version):
            raise Unavailable
        report["driver_file_version"] = version
    return driver


def verify_session(args, connection):
    connection.timeout = 15
    with closing(connection.cursor()) as cursor:
        host, inst, build, spid = cursor.execute(
            """SELECT CAST(SERVERPROPERTY('MachineName') AS nvarchar(128)),
                      CAST(SERVERPROPERTY('InstanceName') AS nvarchar(128)),
                      CAST(SERVERPROPERTY('ProductVersion') AS nvarchar(128)), @@SPID"""
        ).fetchone()
    verify_server(args, dict(machine_name=host, instance_name=inst, product_version=build))
    require(type(spid) is int and spid > 0)
    return spid


def statement_timeout(args, api, report):
    from saltext.mssql.utils._odbc import ODBCError

    report["stage"] = "statement-identity"
    with closing(api.connect(args.instance, api.__pillar__)) as connection:
        spid = verify_session(args, connection)
        report["stage"] = "statement-timeout"
        connection.timeout = 1  # Cursors inherit this at creation.
        with closing(connection.cursor()) as cursor:
            try:
                cursor.execute("WAITFOR DELAY '00:00:03'")
            except ODBCError as exc:
                state, _ = exc.args
                require(state in ("HYT00", "S1T00"))
                report["sqlstate"] = state
            else:
                raise Refused
        report["stage"] = "statement-recovery"
        require(verify_session(args, connection) == spid)
    report["recovery"] = "verified"


def stopped_ping(args, api, provider, driver, report):
    """Keep one local SCM handle open across a shared-memory-only login attempt."""
    import win32service as scm

    service, server = local_target(args.instance)
    trust = "yes" if args.trust_lab_certificate else "no"
    expected = (
        f"DRIVER={{{driver}}};SERVER={{{server}}};DATABASE={{master}};Encrypt=yes;"
        f"TrustServerCertificate={trust};Connection Timeout=2;APP=saltext-mssql;"
        "Trusted_Connection=yes;"
    )
    original = provider.connect
    attempts = 0
    state = None

    def local_login(connection, *, timeout, autocommit):
        nonlocal attempts, state
        attempts += 1
        require(attempts == 1 and connection == expected and timeout == 2 and autocommit is True)
        # Do not let the driver resolve localhost over TCP or named pipes.
        local = expected.replace("SERVER={localhost", "SERVER={lpc:.")
        try:
            handle = original(local, timeout=2, autocommit=True)
        except provider.Error as exc:
            state = exc.args[0] if exc.args else None
            raise
        # Even if the service started, never hand a session to ping for a query.
        handle.close()
        raise Refused

    def stopped(handle):
        code = scm.QueryServiceStatus(handle)[1]
        return type(code) is int and code == scm.SERVICE_STOPPED

    report["stage"] = "service-check"
    with ExitStack() as stack:
        try:
            manager = scm.OpenSCManager(None, None, scm.SC_MANAGER_CONNECT)
            stack.callback(scm.CloseServiceHandle, manager)
            handle = scm.OpenService(manager, service, scm.SERVICE_QUERY_STATUS)
            stack.callback(scm.CloseServiceHandle, handle)
            ready = stopped(handle)
        except Exception:
            raise Unavailable from None
        if not ready:
            raise Unavailable
        report["stage"] = "negative-ping"
        provider.connect = local_login
        try:
            result = api.ping(args.instance, timeout=2)
        finally:
            provider.connect = original
        report["stage"] = "service-recheck"
        require(stopped(handle))
        report["stage"] = "negative-ping"
        negative(args.lane, result)
        require(attempts == 1 and state == result["sqlstate"])
    report.update(sqlstate=state, service_state="stopped", transport="shared-memory", writes=0)


def native(args, report):
    require(sys.platform == "win32" and not any(k in os.environ for k in CI_KEYS))
    import win32api

    guard(args, win32api.GetComputerName())
    report["stage"] = "wheel"
    package = verify_wheel(args)
    report["sha256"] = args.sha256
    import pyodbc

    from saltext.mssql.modules import win_mssql_mod as api

    require(Path(api.__file__).resolve().is_relative_to(package))
    pyodbc.pooling = False
    report["stage"] = "discovery"
    driver = environment(args, api, report)
    cfg = {"driver": driver, "trust_server_certificate": args.trust_lab_certificate}
    instance = args.instance
    api.__pillar__ = {"win_mssql": {"instances": {instance: cfg}}}
    if args.lane == "service-down":
        stopped_ping(args, api, pyodbc, driver, report)
        return True
    if args.lane in ("driver-missing", "timeout"):
        report["stage"] = "negative-ping"
        negative(args.lane, api.ping(instance, timeout=2))
        return True
    if args.lane in ("sql", "limited-sql"):
        if not sys.stdin.isatty():
            raise Unavailable
        cfg.update(
            authentication="sql",
            username=getpass.getpass("Login: "),
            password=getpass.getpass("Password: "),
        )
    report["stage"] = "identity"
    info = api.server_info(instance)
    require(info["result"] is True)
    verify_server(args, info["server"])
    report["stage"] = "permissions"
    probe = api.prerequisites(instance)
    require(probe["result"] is True)
    sql = probe["sql"]
    if args.lane in ("sql", "limited-sql"):
        require(sql["authentication"] == "SQL")
        require(sql["original_login"] == sql["login_name"] == cfg["username"])
    else:
        require(sql["authentication"] in ("NTLM", "KERBEROS", "NEGOTIATE"))
    if args.lane in ("limited", "limited-sql"):
        require(sql["sysadmin"] == sql["alter_settings"] == sql["create_database"] == 0)
        require(probe["requirements"]["configuration"]["status"] == "missing")
    report["stage"] = "catalog"
    with closing(api.connect(instance, api.__pillar__)) as connection:
        verify_session(args, connection)
        with closing(connection.cursor()) as cursor:
            rows = cursor.execute("SELECT name FROM sys.databases ORDER BY name")
            names = [row[0] for row in rows]
        listing = api.database_list(instance, detailed=True)
        require(listing["result"] is True and "master" in names)
        require(names == [db["name"] for db in listing["databases"]])
        if args.lane == "database":
            require(sql["create_database"] == sql["view_any_database"] == 1)
            lifecycle(Database(args, api, connection), report)
    if args.lane == "statement-timeout":
        statement_timeout(args, api, report)
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--local-reviewed", action="store_true")
    parser.add_argument("--lane", choices=LANES, required=True)
    parser.add_argument("--host", required=True)
    parser.add_argument("--instance", required=True)
    parser.add_argument("--build", required=True)
    parser.add_argument("--driver", choices=("17", "18"), required=True)
    parser.add_argument("--wheel", type=Path, required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--trust-lab-certificate", action="store_true")
    parser.add_argument("--write-to")
    args = parser.parse_args()
    args.sha256 = args.sha256.lower()
    logging.disable(logging.CRITICAL)
    report = run(args, native)
    print(json.dumps(report, sort_keys=True))
    return 0 if report["status"] == "passed" and report["executed"] else 1


if __name__ == "__main__":
    sys.exit(main())
