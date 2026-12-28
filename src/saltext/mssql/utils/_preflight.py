"""Local Windows identities and narrowly scoped SQL prerequisite checks."""

SQL = """
SELECT ORIGINAL_LOGIN() AS original_login, SUSER_SNAME() AS login_name,
       CAST(CONNECTIONPROPERTY('auth_scheme') AS nvarchar(40)) AS authentication,
       DB_NAME() AS database_name,
       IS_SRVROLEMEMBER('sysadmin') AS sysadmin,
       HAS_PERMS_BY_NAME(NULL, NULL, 'VIEW ANY DATABASE') AS view_any_database,
       HAS_PERMS_BY_NAME(NULL, NULL, 'ALTER SETTINGS') AS alter_settings,
       HAS_PERMS_BY_NAME(NULL, NULL, 'CREATE ANY DATABASE') AS create_database,
       HAS_PERMS_BY_NAME(NULL, NULL, 'ALTER ANY AVAILABILITY GROUP') AS alter_ag,
       HAS_PERMS_BY_NAME(NULL, NULL, 'ALTER ANY SERVER AUDIT') AS alter_audit,
       HAS_PERMS_BY_NAME(DB_NAME(), 'DATABASE', 'BACKUP DATABASE') AS backup_database
"""


def identity(name, host):
    kind = "unknown"
    value = (name or "").casefold()
    domain, sep, account = value.partition("\\")
    if value in ("localsystem", r"nt authority\system"):
        kind = "local_system"
    elif domain == "nt service" and account:
        kind = "virtual_service"
    elif domain == "nt authority":
        kind = "builtin"
    elif sep and account:
        if domain in (".", host.casefold()):
            kind = "local_user"
        elif account.endswith("$"):
            kind = "managed_or_machine"
        else:
            kind = "domain_user"
    return {"name": name, "kind": kind}


def _account(service):
    import win32service as scm

    manager = scm.OpenSCManager(None, None, scm.SC_MANAGER_CONNECT)
    try:
        handle = scm.OpenService(manager, service, scm.SERVICE_QUERY_CONFIG)
        try:
            return scm.QueryServiceConfig(handle)[7]
        finally:
            scm.CloseServiceHandle(handle)
    finally:
        scm.CloseServiceHandle(manager)


def _process():
    import win32api
    import win32con
    import win32security

    token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
    try:
        sid = win32security.GetTokenInformation(token, win32security.TokenUser)[0]
        if win32security.ConvertSidToStringSid(sid) == "S-1-5-18":
            return "LocalSystem"
        user, domain, _ = win32security.LookupAccountSid(None, sid)
        return domain + "\\" + user
    finally:
        token.Close()


def _admin():
    import ctypes

    return bool(ctypes.windll.shell32.IsUserAnAdmin())


def _optional(fn, *args):
    try:
        return fn(*args)
    except Exception:
        return None


def windows(instance):
    import os

    host = os.environ.get("COMPUTERNAME", "")
    engine = "MSSQLSERVER" if instance.upper() == "MSSQLSERVER" else "MSSQL$" + instance
    return {
        "process": identity(_optional(_process), host),
        "minion_service": identity(_optional(_account, "salt-minion"), host),
        "engine_service": identity(_optional(_account, engine), host),
        "administrator": _optional(_admin),
    }


def requirements(sql, windows, scoped):
    checks = {}

    def add(feature, key, permission, admin=False, files=None):
        grant = (sql or {}).get(key)
        if key == "backup_database" and not scoped:
            grant = None
        rights = {"sql": permission}
        values = {"sql": grant}
        if admin:
            rights["windows"] = "Local administrator for host configuration"
            values["windows"] = windows["administrator"]
        if files:
            rights["service_files"] = files
            values["service_files"] = None  # The caller token cannot prove service ACLs.
        missing = [k for k, v in values.items() if v == 0]
        unknown = [k for k, v in values.items() if v is None]
        checks[feature] = {**rights, "missing": missing, "unknown": unknown,
                           "status": "missing" if missing else "unknown" if unknown else "met"}

    add("inventory", "view_any_database", "VIEW ANY DATABASE (offline databases may remain hidden)")
    add("configuration", "alter_settings", "ALTER SETTINGS")
    add("agent", "sysadmin", "sysadmin for fail-safe operator changes")
    add("backup", "backup_database", "BACKUP DATABASE on target", files="Engine: write backup destination")
    add("restore", "create_database", "CREATE ANY DATABASE for new database restore",
        files="Engine: read backup, write data and log directories")
    add("ag", "alter_ag", "ALTER ANY AVAILABILITY GROUP (server-wide changes)")
    add("replication", "sysadmin", "sysadmin for distributor setup", files="Agent: snapshot directory access")
    add("audit", "alter_audit", "ALTER ANY SERVER AUDIT")
    add("reporting", "sysadmin", "sysadmin for catalog provisioning", admin=True,
        files="Report Server: configuration and key directory access")
    return checks
